"""SQLiteContextStore and SQLiteFactStore."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from decimal import Decimal
from typing import Any, Iterator
from uuid import UUID

from sinmonto import (
    BackendError,
    ContextStore,
    Fact,
    FactStore,
    FrozenContext,
    StaleContextError,
)

from ._codec import CodecError, decode, encode
from ._errors import UnsupportedValueError

#: Version of the tables and of the stored encoding. A database written by a
#: newer version is refused, never reinterpreted.
SCHEMA_VERSION = 1

_JOURNAL_MODES = ("wal", "delete")
_INT64_MIN, _INT64_MAX = -(2**63), 2**63 - 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sinmonto_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sinmonto_contexts (
    namespace  TEXT    NOT NULL,
    entity_id  TEXT    NOT NULL,
    version    INTEGER NOT NULL,
    timestamp  TEXT    NOT NULL,
    causality  TEXT    NOT NULL,
    vals       TEXT    NOT NULL,
    PRIMARY KEY (namespace, entity_id)
);
CREATE TABLE IF NOT EXISTS sinmonto_facts (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace  TEXT    NOT NULL,
    fact_id    TEXT    NOT NULL,
    entity_id  TEXT    NOT NULL,
    fact_type  TEXT    NOT NULL,
    timestamp  TEXT    NOT NULL,
    ts_approx  REAL,
    causality  TEXT    NOT NULL,
    payload    TEXT    NOT NULL,
    UNIQUE (namespace, fact_id)
);
CREATE INDEX IF NOT EXISTS sinmonto_facts_entity
    ON sinmonto_facts (namespace, entity_id, seq);
CREATE INDEX IF NOT EXISTS sinmonto_facts_time
    ON sinmonto_facts (namespace, ts_approx);
CREATE TABLE IF NOT EXISTS sinmonto_fact_counts (
    namespace TEXT    PRIMARY KEY,
    n         INTEGER NOT NULL
);
"""


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    """True if SQLite reported SQLITE_BUSY or SQLITE_LOCKED."""
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return code & 0xFF in (5, 6)  # SQLITE_BUSY, SQLITE_LOCKED
    message = str(exc).lower()
    return "locked" in message or "busy" in message


class _Database:
    """One SQLite connection, guarded by a thread lock.

    Threads of one process are serialized by the lock; processes are
    coordinated by SQLite's own file lock (BEGIN IMMEDIATE takes the write
    lock at the start of each write transaction).
    """

    def __init__(self, path: str | os.PathLike[str], busy_timeout: float,
                 journal_mode: str) -> None:
        if isinstance(busy_timeout, bool) or not isinstance(busy_timeout, (int, float)) \
                or busy_timeout < 0:
            raise ValueError("busy_timeout must be a number of seconds >= 0")
        if journal_mode not in _JOURNAL_MODES:
            raise ValueError(f"journal_mode must be one of {_JOURNAL_MODES}")
        self._path = os.fspath(path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(
                self._path,
                timeout=float(busy_timeout),
                isolation_level=None,
                check_same_thread=False,
            )
        except sqlite3.Error as exc:
            raise BackendError(
                f"cannot open SQLite database {self._path!r}: {exc}"
            ) from exc
        self._conn = conn
        try:
            conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout * 1000)}")
            self._set_journal_mode(journal_mode, float(busy_timeout))
            self._init_schema()
        except BaseException as exc:
            conn.close()
            self._conn = None
            if isinstance(exc, sqlite3.Error):
                raise BackendError(
                    f"cannot open SQLite database {self._path!r}: {exc}"
                ) from exc
            raise

    def _set_journal_mode(self, journal_mode: str, busy_timeout: float) -> None:
        """Switch the journal mode, retrying while another connection is busy.

        SQLite does not call its busy handler when a switch to or from WAL
        meets a lock held by another connection: the switch fails at once
        with "database is locked", for example when several processes open
        the same new file at the same moment. The switch is retried until
        ``busy_timeout`` has elapsed. The mode is stored in the database
        file, so a database already in the requested mode is left as it is.
        """
        conn = self._conn
        assert conn is not None
        deadline = time.monotonic() + busy_timeout
        delay = 0.005
        while True:
            try:
                current = conn.execute("PRAGMA journal_mode").fetchone()[0]
                if str(current).lower() != journal_mode:
                    conn.execute(f"PRAGMA journal_mode = {journal_mode}").fetchone()
                return
            except sqlite3.OperationalError as exc:
                remaining = deadline - time.monotonic()
                if not _is_busy(exc) or remaining <= 0:
                    raise
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 0.1)

    def _init_schema(self) -> None:
        conn = self._conn
        assert conn is not None
        conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    conn.execute(statement)
            row = conn.execute(
                "SELECT value FROM sinmonto_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO sinmonto_meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            elif row[0] != str(SCHEMA_VERSION):
                raise BackendError(
                    f"SQLite database {self._path!r} has sinmonto schema version "
                    f"{row[0]!r}; this version of sinmonto-sqlite reads version "
                    f"{SCHEMA_VERSION} only"
                )
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    @contextmanager
    def read(self, operation: str) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._connection(operation)
            except sqlite3.Error as exc:
                raise self._backend_error(operation, exc) from exc

    @contextmanager
    def write(self, operation: str) -> Iterator[sqlite3.Connection]:
        """A write transaction: BEGIN IMMEDIATE ... COMMIT, ROLLBACK on error.

        sqlite3 errors become BackendError; other exceptions (such as
        StaleContextError) pass through unchanged after the rollback.
        """
        with self._lock:
            conn = self._connection(operation)
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.Error as exc:
                raise self._backend_error(operation, exc) from exc
            try:
                yield conn
            except BaseException as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                if isinstance(exc, sqlite3.Error):
                    raise self._backend_error(operation, exc) from exc
                raise
            try:
                conn.execute("COMMIT")
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise self._backend_error(operation, exc) from exc

    def _connection(self, operation: str) -> sqlite3.Connection:
        if self._conn is None:
            raise BackendError(
                f"{operation}: the store for {self._path!r} is closed"
            )
        return self._conn

    def _backend_error(self, operation: str, exc: BaseException) -> BackendError:
        return BackendError(f"{operation} failed on SQLite database {self._path!r}: {exc}")

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None


def _check_namespace(namespace: Any) -> str:
    if type(namespace) is not str:
        raise TypeError("namespace must be a str")
    return namespace


def _decoded(db_path: str, what: str, text: str) -> Any:
    try:
        return decode(text)
    except CodecError as exc:
        raise BackendError(f"corrupted {what} in SQLite database {db_path!r}: {exc}") from exc


def _check_str(value: Any, name: str) -> str:
    if type(value) is not str:
        raise UnsupportedValueError(
            f"{name}: {type(value).__name__} is not supported; expected str"
        )
    return value


def _check_decimal(value: Any, name: str) -> Decimal:
    if type(value) is not Decimal:
        raise UnsupportedValueError(
            f"{name}: {type(value).__name__} is not supported; expected decimal.Decimal"
        )
    return value


def _approx(value: Decimal) -> float | None:
    """float(value), used only to pre-filter rows with an index.

    Rounding to float is monotonic, so a filter on the approximation keeps
    every row that the exact Decimal comparison keeps. NaN has no order: None.
    """
    if value.is_nan():
        return None
    return float(value)


class SQLiteContextStore(ContextStore):
    """Durable ``ContextStore``: the latest ``FrozenContext`` of each entity.

    ``save()`` compares the version and writes in one SQLite write
    transaction (``BEGIN IMMEDIATE``): between threads and between processes
    that share the file, two saves of the same version cannot both succeed;
    the second raises ``StaleContextError``.

    Retention: one row per entity (its latest context), kept without cap or
    automatic eviction. Evicting a context would restart the entity at
    version 1 and silently reset its state.

    :param path: the database file (created if missing). Both stores may share
        one file.
    :param namespace: isolates the entities of several tenants in one file.
    :param busy_timeout: seconds to wait for the write lock before raising
        ``BackendError``.
    :param journal_mode: ``"wal"`` (default) or ``"delete"``. WAL does not work
        on a network file system.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        namespace: str = "",
        busy_timeout: float = 5.0,
        journal_mode: str = "wal",
    ) -> None:
        self._namespace = _check_namespace(namespace)
        self._db = _Database(path, busy_timeout, journal_mode)

    @property
    def namespace(self) -> str:
        return self._namespace

    def get_latest(self, entity_id: str) -> FrozenContext | None:
        with self._db.read("get_latest") as conn:
            row = conn.execute(
                "SELECT version, timestamp, causality, vals FROM sinmonto_contexts "
                "WHERE namespace = ? AND entity_id = ?",
                (self._namespace, entity_id),
            ).fetchone()
        if row is None:
            return None
        version, timestamp, causality, vals = row
        try:
            ts = Decimal(timestamp)
        except ArithmeticError as exc:
            raise BackendError(
                f"corrupted context timestamp in SQLite database {self._db._path!r}"
            ) from exc
        return FrozenContext(
            entity_id=entity_id,
            version=version,
            values=_decoded(self._db._path, "context values", vals),
            causality=_decoded(self._db._path, "context causality", causality),
            timestamp=ts,
        )

    def save(self, frozen: FrozenContext) -> None:
        if not isinstance(frozen, FrozenContext):
            raise TypeError("save() expects a FrozenContext")
        entity_id = _check_str(frozen.entity_id, "entity_id")
        version = frozen.version
        if type(version) is not int or not _INT64_MIN <= version <= _INT64_MAX:
            raise UnsupportedValueError(
                "version: expected an int that fits in 64 bits"
            )
        timestamp = str(_check_decimal(frozen.timestamp, "timestamp"))
        vals = encode(frozen.values, "values")
        causality = encode(frozen.causality, "causality")
        with self._db.write("save") as conn:
            row = conn.execute(
                "SELECT version FROM sinmonto_contexts "
                "WHERE namespace = ? AND entity_id = ?",
                (self._namespace, entity_id),
            ).fetchone()
            if row is not None and version <= row[0]:
                raise StaleContextError(entity_id, row[0], version)
            conn.execute(
                "INSERT OR REPLACE INTO sinmonto_contexts "
                "(namespace, entity_id, version, timestamp, causality, vals) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (self._namespace, entity_id, version, timestamp, causality, vals),
            )

    def close(self) -> None:
        """Close the connection. Later calls raise ``BackendError``."""
        self._db.close()

    def __enter__(self) -> "SQLiteContextStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


class SQLiteFactStore(FactStore):
    """Durable ``FactStore`` with the semantics of ``InMemoryFactStore``.

    Appending a known ``fact_id`` again updates the stored fact without a
    duplicate and keeps its position; ``query()`` returns facts in insertion
    order, ``since`` and ``until`` included. Each ``query()`` is one SQL
    statement, so it sees a consistent state.

    Retention, within the store's namespace:

    - ``max_facts`` (default 100,000, like ``InMemoryFactStore``; ``None``
      for no limit): when a new ``fact_id`` is appended beyond the limit, the
      oldest facts are deleted in the same transaction;
    - ``max_age`` (default ``None``, no age limit): a ``Decimal`` in the unit of
      ``Fact.timestamp``. A fact whose timestamp is earlier than
      ``clock.now() - max_age`` is never returned and is deleted at the next
      ``append()``. Requires ``clock`` (time is injected, never read here).

    :param clock: any object whose ``now()`` returns a finite ``Decimal``, such
        as a sinmonto ``Clock``; required with ``max_age``.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        namespace: str = "",
        max_facts: int | None = 100_000,
        max_age: Decimal | int | None = None,
        clock: Any = None,
        busy_timeout: float = 5.0,
        journal_mode: str = "wal",
    ) -> None:
        self._namespace = _check_namespace(namespace)
        if max_facts is not None and (type(max_facts) is not int or max_facts < 1):
            raise ValueError("max_facts must be an int >= 1, or None for no limit")
        if max_age is not None:
            if type(max_age) is int:
                max_age = Decimal(max_age)
            if type(max_age) is not Decimal or not max_age.is_finite() or max_age < 0:
                raise ValueError("max_age must be a finite Decimal >= 0, or None")
            if clock is None or not callable(getattr(clock, "now", None)):
                raise ValueError("max_age requires a clock (an object with now())")
        self._max_facts = max_facts
        self._max_age: Decimal | None = max_age
        self._clock = clock
        self._db = _Database(path, busy_timeout, journal_mode)
        with self._db.write("open") as conn:
            conn.execute(
                "INSERT OR IGNORE INTO sinmonto_fact_counts (namespace, n) "
                "SELECT ?, COUNT(*) FROM sinmonto_facts WHERE namespace = ?",
                (self._namespace, self._namespace),
            )

    @property
    def namespace(self) -> str:
        return self._namespace

    @property
    def max_facts(self) -> int | None:
        """Maximum number of facts kept in the namespace (None: no limit)."""
        return self._max_facts

    @property
    def max_age(self) -> Decimal | None:
        """Maximum age of a returned fact, in the unit of its timestamp."""
        return self._max_age

    def _cutoff(self) -> Decimal | None:
        if self._max_age is None:
            return None
        now = self._clock.now()
        if type(now) is not Decimal or not now.is_finite():
            raise ValueError(
                f"clock.now() must return a finite Decimal; got {type(now).__name__}"
            )
        return now - self._max_age

    def append(self, fact: Fact) -> None:
        if not isinstance(fact, Fact):
            raise TypeError("append() expects a Fact")
        if type(fact.fact_id) is not UUID:
            raise UnsupportedValueError("fact_id: expected uuid.UUID")
        fact_id = str(fact.fact_id)
        entity_id = _check_str(fact.entity_id, "entity_id")
        fact_type = _check_str(fact.fact_type, "fact_type")
        ts = _check_decimal(fact.timestamp, "timestamp")
        payload = encode(fact.payload, "payload")
        causality = encode(fact.causality, "causality")
        cutoff = self._cutoff()
        ns = self._namespace
        with self._db.write("append") as conn:
            cur = conn.execute(
                "UPDATE sinmonto_facts SET entity_id = ?, fact_type = ?, timestamp = ?, "
                "ts_approx = ?, causality = ?, payload = ? "
                "WHERE namespace = ? AND fact_id = ?",
                (entity_id, fact_type, str(ts), _approx(ts), causality, payload, ns, fact_id),
            )
            if cur.rowcount == 0:
                conn.execute(
                    "INSERT INTO sinmonto_facts (namespace, fact_id, entity_id, fact_type, "
                    "timestamp, ts_approx, causality, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (ns, fact_id, entity_id, fact_type, str(ts), _approx(ts), causality, payload),
                )
                conn.execute(
                    "UPDATE sinmonto_fact_counts SET n = n + 1 WHERE namespace = ?", (ns,)
                )
            if cutoff is not None:
                self._delete_older_than(conn, cutoff)
            if self._max_facts is not None:
                (count,) = conn.execute(
                    "SELECT n FROM sinmonto_fact_counts WHERE namespace = ?", (ns,)
                ).fetchone()
                excess = count - self._max_facts
                if excess > 0:
                    cur = conn.execute(
                        "DELETE FROM sinmonto_facts WHERE seq IN ("
                        "SELECT seq FROM sinmonto_facts WHERE namespace = ? "
                        "ORDER BY seq LIMIT ?)",
                        (ns, excess),
                    )
                    conn.execute(
                        "UPDATE sinmonto_fact_counts SET n = n - ? WHERE namespace = ?",
                        (cur.rowcount, ns),
                    )

    def _delete_older_than(self, conn: sqlite3.Connection, cutoff: Decimal) -> None:
        ns = self._namespace
        rows = conn.execute(
            "SELECT seq, timestamp FROM sinmonto_facts "
            "WHERE namespace = ? AND ts_approx <= ?",
            (ns, _approx(cutoff)),
        ).fetchall()
        expired = [(seq,) for seq, ts in rows if _older(ts, cutoff)]
        if expired:
            conn.executemany("DELETE FROM sinmonto_facts WHERE seq = ?", expired)
            conn.execute(
                "UPDATE sinmonto_fact_counts SET n = n - ? WHERE namespace = ?",
                (len(expired), ns),
            )

    def get(self, fact_id: UUID) -> Fact | None:
        if type(fact_id) is not UUID:
            return None
        cutoff = self._cutoff()
        with self._db.read("get") as conn:
            row = conn.execute(
                "SELECT fact_id, entity_id, fact_type, timestamp, causality, payload "
                "FROM sinmonto_facts WHERE namespace = ? AND fact_id = ?",
                (self._namespace, str(fact_id)),
            ).fetchone()
        if row is None:
            return None
        if cutoff is not None and _older(row[3], cutoff):
            return None
        return self._fact(row)

    def query(
        self,
        entity_id: str,
        since: Decimal | None = None,
        until: Decimal | None = None,
    ) -> tuple[Fact, ...]:
        since = _bound(since, "since")
        until = _bound(until, "until")
        cutoff = self._cutoff()
        sql = (
            "SELECT fact_id, entity_id, fact_type, timestamp, causality, payload "
            "FROM sinmonto_facts WHERE namespace = ? AND entity_id = ?"
        )
        params: list[Any] = [self._namespace, entity_id]
        if since is not None and not since.is_nan():
            sql += " AND ts_approx >= ?"
            params.append(_approx(since))
        if until is not None and not until.is_nan():
            sql += " AND ts_approx <= ?"
            params.append(_approx(until))
        sql += " ORDER BY seq"
        with self._db.read("query") as conn:
            rows = conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            ts = _ts(row[3], self._db._path)
            if ts.is_nan():
                # No order: kept only without bounds (the SQL filter already
                # dropped it when a bound is given), and it never expires.
                if since is None and until is None:
                    result.append(self._fact(row))
                continue
            if since is not None and ts < since:
                continue
            if until is not None and ts > until:
                continue
            if cutoff is not None and ts < cutoff:
                continue
            result.append(self._fact(row))
        return tuple(result)

    def _fact(self, row: tuple) -> Fact:
        fact_id, entity_id, fact_type, timestamp, causality, payload = row
        path = self._db._path
        try:
            fid = UUID(fact_id)
        except ValueError as exc:
            raise BackendError(f"corrupted fact_id in SQLite database {path!r}") from exc
        return Fact(
            fact_id=fid,
            entity_id=entity_id,
            fact_type=fact_type,
            _payload=_decoded(path, "fact payload", payload),
            timestamp=_ts(timestamp, path),
            causality=_decoded(path, "fact causality", causality),
        )

    def close(self) -> None:
        """Close the connection. Later calls raise ``BackendError``."""
        self._db.close()

    def __enter__(self) -> "SQLiteFactStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def _ts(text: str, path: str) -> Decimal:
    try:
        return Decimal(text)
    except ArithmeticError as exc:
        raise BackendError(f"corrupted fact timestamp in SQLite database {path!r}") from exc


def _older(text: str, cutoff: Decimal) -> bool:
    ts = Decimal(text)
    return not ts.is_nan() and ts < cutoff


def _bound(value: Any, name: str) -> Decimal | None:
    if value is None:
        return None
    if type(value) is int:
        return Decimal(value)
    if type(value) is not Decimal:
        raise TypeError(f"{name} must be a Decimal, an int or None")
    return value

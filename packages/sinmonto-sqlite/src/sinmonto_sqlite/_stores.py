"""SQLiteContextStore and SQLiteFactStore."""

from __future__ import annotations

import decimal
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterable, Sequence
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
    codec,
)

#: Version of the tables and of the stored encoding. A database written by a
#: newer version is refused, never reinterpreted.
SCHEMA_VERSION = 1

_JOURNAL_MODES = ("wal", "delete")
_VERSION_MAX = 2**63 - 1  # SQLite INTEGER: signed 64 bits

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


# -- identifiers, timestamps, exact arithmetic -----------------------------------

def _key(name: str) -> str | bytes:
    """The SQL value of an identifier (namespace, entity_id, fact_type).

    SQLite text is UTF-8, which has no form for a lone surrogate (U+D800 to
    U+DFFF); a Python ``str``, hence a sinmonto identifier, may hold one (JSON
    ``"\\ud800"``, a file name decoded with ``surrogateescape``). Such an
    identifier is stored as a BLOB, in the "surrogatepass" UTF-8 form, and
    every other one as TEXT. SQLite never finds a BLOB equal to a TEXT, so
    each identifier has exactly one stored form and lookups stay exact.
    """
    if name.isascii():
        return name
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return name.encode("utf-8", "surrogatepass")
    return name


def _name(value: Any) -> str:
    """Inverse of ``_key`` for a value read from the database."""
    if type(value) is bytes:
        return value.decode("utf-8", "surrogatepass")
    if type(value) is not str:
        raise ValueError(f"expected text, found {type(value).__name__}")
    return value


# str(Decimal) follows the decimal context of the thread (an exponent written
# "e" when capitals is 0): timestamps are written through a fixed context.
_TEXT_CONTEXT = decimal.Context(capitals=1)


def _timestamp_text(value: Decimal) -> str:
    return _TEXT_CONTEXT.to_sci_string(value)


def _approx(value: Decimal) -> float:
    """float(value), used only to pre-filter rows with an index.

    Rounding a finite Decimal to the nearest float is monotonic (infinite
    beyond the float range), so a filter on the approximation keeps every row
    that the exact Decimal comparison keeps.
    """
    return float(value)


def _exact_difference(a: Decimal, b: Decimal) -> Decimal:
    """a - b for finite Decimals, exact whatever the decimal context of the
    thread (its precision would otherwise round the result)."""
    exponent = min(a.as_tuple().exponent, b.as_tuple().exponent)
    digits = max(a.adjusted(), b.adjusted(), exponent) - exponent + 2
    context = decimal.Context(prec=digits, Emax=decimal.MAX_EMAX,
                              Emin=decimal.MIN_EMIN, traps=[decimal.Inexact,
                                                            decimal.InvalidOperation])
    return context.subtract(a, b)


def _check_bound(value: Any, name: str) -> Decimal | None:
    """A bound of query(): None, an int or a finite Decimal (as in the core)."""
    if value is None:
        return None
    if type(value) is int:
        return Decimal(value)
    if type(value) is not Decimal:
        raise TypeError(f"{name} must be a Decimal, an int or None; got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal; got {_timestamp_text(value)}")
    return value


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    """True if SQLite reported SQLITE_BUSY or SQLITE_LOCKED."""
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return code & 0xFF in (5, 6)  # SQLITE_BUSY, SQLITE_LOCKED
    message = str(exc).lower()
    return "locked" in message or "busy" in message


# -- reading rows ----------------------------------------------------------------

class _RowError(Exception):
    """A stored row that sinmonto cannot read back (see ``verify``)."""


# sinmonto-sqlite 0.1 wrote decimals with str(), which follows the decimal
# context of the thread: under capitals = 0 their exponent letter is "e"
# ("1e+3"), the only way its rows can differ from canonical format 1. A tag
# is matched only outside strings: inside a JSON string, quotes are escaped.
_LEGACY_EXPONENT = re.compile(r'(\{"t":"decimal","v":"-?\d+(?:\.\d+)?)e([+-]\d+"\})')


def _decoded(text: Any, what: str) -> Any:
    if type(text) is not str:
        raise _RowError(f"{what}: expected text, found {type(text).__name__}")
    try:
        return codec.decode(text)
    except codec.CodecError as exc:
        upper = _LEGACY_EXPONENT.sub(r"\1E\2", text)
        if upper != text:
            try:
                return codec.decode(upper)
            except codec.CodecError:
                pass
        raise _RowError(f"{what}: {exc}") from exc


def _context_from_row(entity_id: str, row: tuple) -> FrozenContext:
    version, timestamp, causality, vals = row
    try:
        return FrozenContext(
            entity_id=entity_id,
            version=version,
            values=_decoded(vals, "values"),
            causality=_decoded(causality, "causality"),
            timestamp=Decimal(timestamp) if type(timestamp) is str else timestamp,
        )
    except _RowError:
        raise
    except (TypeError, ValueError, ArithmeticError) as exc:
        raise _RowError(str(exc)) from exc


def _fact_from_row(row: tuple) -> Fact:
    fact_id, entity_id, fact_type, timestamp, causality, payload = row
    try:
        return Fact(
            fact_id=UUID(fact_id) if type(fact_id) is str else fact_id,
            entity_id=_name(entity_id),
            fact_type=_name(fact_type),
            _payload=_decoded(payload, "payload"),
            timestamp=Decimal(timestamp) if type(timestamp) is str else timestamp,
            causality=_decoded(causality, "causality"),
        )
    except _RowError:
        raise
    except (TypeError, ValueError, ArithmeticError) as exc:
        raise _RowError(str(exc)) from exc


# -- the database ------------------------------------------------------------------

def _create_private(path: str) -> None:
    """Create a missing database file, readable and writable by its owner only.

    SQLite gives its journal files (``-wal``, ``-shm``, ``-journal``) the
    permissions of the database file. An existing file is left as it is; an
    in-memory or temporary database (``":memory:"``, ``""``) has no file.
    If the file cannot be created here, ``sqlite3`` reports the cause.
    """
    if path in ("", ":memory:"):
        return
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        return
    os.close(fd)


class _Database:
    """One SQLite connection, guarded by a thread lock.

    Threads of one process are serialized by the lock; processes are
    coordinated by SQLite's own file lock (BEGIN IMMEDIATE takes the write
    lock at the start of each write transaction).
    """

    def __init__(self, path: str | os.PathLike[str], busy_timeout: float,
                 journal_mode: str) -> None:
        if isinstance(busy_timeout, bool) or not isinstance(busy_timeout, (int, float)) \
                or not busy_timeout >= 0 or busy_timeout == float("inf"):
            raise ValueError("busy_timeout must be a finite number of seconds >= 0")
        if journal_mode not in _JOURNAL_MODES:
            raise ValueError(f"journal_mode must be one of {_JOURNAL_MODES}")
        self._path = os.fspath(path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        _create_private(self._path)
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

    @property
    def path(self) -> str:
        return self._path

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

    def unreadable(self, what: str, exc: _RowError) -> BackendError:
        """The error for a stored row that cannot be read back.

        Its message names the row, never a stored value; its cause is the
        error of the codec or of sinmonto that refused the row.
        """
        return BackendError(
            f"{what} in SQLite database {self._path!r} cannot be read: {exc} "
            "(run `python -m sinmonto_sqlite verify` on the file to list such rows)"
        )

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


def _contexts_argument(contexts: Iterable[FrozenContext]) -> tuple[FrozenContext, ...]:
    """The argument of save_all(): FrozenContext objects, at most one per
    entity (the rules of sinmonto's InMemoryContextStore)."""
    items = tuple(contexts)
    seen: set[str] = set()
    for ctx in items:
        if not isinstance(ctx, FrozenContext):
            raise TypeError(
                f"save_all() expects FrozenContext objects; got {type(ctx).__name__}"
            )
        if ctx.entity_id in seen:
            raise ValueError(
                f"save_all(): two contexts for entity {ctx.entity_id!r} in one call"
            )
        seen.add(ctx.entity_id)
        if ctx.version > _VERSION_MAX:
            raise BackendError(
                f"context version of entity {ctx.entity_id!r} is above 2**63 - 1, "
                "the largest integer SQLite stores"
            )
    return items


class SQLiteContextStore(ContextStore):
    """Durable ``ContextStore``: the latest ``FrozenContext`` of each entity.

    ``save_all()`` compares the versions and writes every context of an
    evaluation in one SQLite write transaction (``BEGIN IMMEDIATE``): all
    are saved, or none. Between threads and between processes that share
    the file, two saves of the same version cannot both succeed; the second
    raises ``StaleContextError`` and writes nothing.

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
        self._ns = _key(self._namespace)
        self._db = _Database(path, busy_timeout, journal_mode)

    @property
    def namespace(self) -> str:
        return self._namespace

    def get_latest(self, entity_id: str) -> FrozenContext | None:
        if type(entity_id) is not str:
            return None  # no context is stored under anything but a str
        with self._db.read("get_latest") as conn:
            row = conn.execute(
                "SELECT version, timestamp, causality, vals FROM sinmonto_contexts "
                "WHERE namespace = ? AND entity_id = ?",
                (self._ns, _key(entity_id)),
            ).fetchone()
        if row is None:
            return None
        try:
            return _context_from_row(entity_id, row)
        except _RowError as exc:
            raise self._db.unreadable(
                f"the context of entity {entity_id!r}", exc
            ) from (exc.__cause__ or exc)

    def save_all(self, contexts: Sequence[FrozenContext]) -> None:
        items = _contexts_argument(contexts)
        if not items:
            return
        rows = [
            (self._ns, _key(ctx.entity_id), ctx.version, _timestamp_text(ctx.timestamp),
             codec.encode(ctx.causality), codec.encode(ctx.values))
            for ctx in items
        ]
        with self._db.write("save_all") as conn:
            for ctx, row in zip(items, rows):
                stored = conn.execute(
                    "SELECT version FROM sinmonto_contexts "
                    "WHERE namespace = ? AND entity_id = ?",
                    (self._ns, row[1]),
                ).fetchone()
                if stored is not None and ctx.version <= stored[0]:
                    raise StaleContextError(ctx.entity_id, stored[0], ctx.version)
            conn.executemany(
                "INSERT OR REPLACE INTO sinmonto_contexts "
                "(namespace, entity_id, version, timestamp, causality, vals) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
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
      ``clock.now() - max_age`` (computed exactly) is never returned and is
      deleted at the next ``append()``. Requires ``clock`` (time is injected,
      never read here).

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
        self._ns = _key(self._namespace)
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
        # The count that drives max_facts is recomputed at each opening, so
        # that rows deleted by hand do not leave it wrong.
        with self._db.write("open") as conn:
            conn.execute(
                "INSERT OR REPLACE INTO sinmonto_fact_counts (namespace, n) "
                "SELECT ?, COUNT(*) FROM sinmonto_facts WHERE namespace = ?",
                (self._ns, self._ns),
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
        return _exact_difference(now, self._max_age)

    def append(self, fact: Fact) -> None:
        if not isinstance(fact, Fact):
            raise TypeError(f"append() expects a Fact; got {type(fact).__name__}")
        fact_id = str(fact.fact_id)
        entity_id = _key(fact.entity_id)
        fact_type = _key(fact.fact_type)
        ts = fact.timestamp
        payload = codec.encode(fact.payload)
        causality = codec.encode(fact.causality)
        cutoff = self._cutoff()
        ns = self._ns
        with self._db.write("append") as conn:
            cur = conn.execute(
                "UPDATE sinmonto_facts SET entity_id = ?, fact_type = ?, timestamp = ?, "
                "ts_approx = ?, causality = ?, payload = ? "
                "WHERE namespace = ? AND fact_id = ?",
                (entity_id, fact_type, _timestamp_text(ts), _approx(ts), causality,
                 payload, ns, fact_id),
            )
            if cur.rowcount == 0:
                conn.execute(
                    "INSERT INTO sinmonto_facts (namespace, fact_id, entity_id, fact_type, "
                    "timestamp, ts_approx, causality, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (ns, fact_id, entity_id, fact_type, _timestamp_text(ts), _approx(ts),
                     causality, payload),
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
        ns = self._ns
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
                (self._ns, str(fact_id)),
            ).fetchone()
        if row is None:
            return None
        fact = self._fact(row)
        if cutoff is not None and fact.timestamp < cutoff:
            return None
        return fact

    def query(
        self,
        entity_id: str,
        since: Decimal | None = None,
        until: Decimal | None = None,
    ) -> tuple[Fact, ...]:
        since = _check_bound(since, "since")
        until = _check_bound(until, "until")
        if type(entity_id) is not str:
            return ()  # no fact is stored under anything but a str
        cutoff = self._cutoff()
        sql = (
            "SELECT fact_id, entity_id, fact_type, timestamp, causality, payload "
            "FROM sinmonto_facts WHERE namespace = ? AND entity_id = ?"
        )
        params: list[Any] = [self._ns, _key(entity_id)]
        # A row without approximation (a NaN timestamp written by 0.1) is
        # read whatever the bounds: reading it reports the problem, instead
        # of an answer that silently leaves it out.
        if since is not None:
            sql += " AND (ts_approx >= ? OR ts_approx IS NULL)"
            params.append(_approx(since))
        if until is not None:
            sql += " AND (ts_approx <= ? OR ts_approx IS NULL)"
            params.append(_approx(until))
        sql += " ORDER BY seq"
        with self._db.read("query") as conn:
            rows = conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            fact = self._fact(row)
            ts = fact.timestamp
            if since is not None and ts < since:
                continue
            if until is not None and ts > until:
                continue
            if cutoff is not None and ts < cutoff:
                continue
            result.append(fact)
        return tuple(result)

    def _fact(self, row: tuple) -> Fact:
        try:
            return _fact_from_row(row)
        except _RowError as exc:
            raise self._db.unreadable(f"the fact {row[0]!r}", exc) from (exc.__cause__ or exc)

    def close(self) -> None:
        """Close the connection. Later calls raise ``BackendError``."""
        self._db.close()

    def __enter__(self) -> "SQLiteFactStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def _older(text: Any, cutoff: Decimal) -> bool:
    """True if a stored timestamp is before the cutoff. A timestamp that
    cannot be read is never "older": the row stays, and reading it reports
    the problem."""
    try:
        ts = Decimal(text)
    except (TypeError, ValueError, ArithmeticError):
        return False
    return ts.is_finite() and ts < cutoff

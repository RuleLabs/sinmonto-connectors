"""Behaviour specific to SQLite: errors, defaults, configuration."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from decimal import Decimal
from uuid import uuid4

import _support  # noqa: F401
from sinmonto import (
    BackendError,
    Fact,
    FrozenContext,
    InMemoryFactStore,
    ManualClock,
    StaleContextError,
)

from sinmonto_sqlite import (
    SCHEMA_VERSION,
    SQLiteContextStore,
    SQLiteFactStore,
    UnsupportedValueError,
)


def _ctx(version: int, values: dict | None = None) -> FrozenContext:
    return FrozenContext(entity_id="e1", version=version, values=values or {},
                         causality=(), timestamp=Decimal(1))


def _fact(ts: str = "1") -> Fact:
    return Fact(fact_id=uuid4(), entity_id="e1", fact_type="t", _payload={"k": 1},
                timestamp=Decimal(ts))


class SQLiteSpecificTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="sinmonto-sqlite-")
        self.path = os.path.join(self.dir, "store.db")

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    # -- defaults ------------------------------------------------------------

    def test_default_retention_matches_in_memory_fact_store(self) -> None:
        with SQLiteFactStore(self.path) as store:
            self.assertEqual(store.max_facts, 100_000)
            self.assertIsNone(store.max_age)
        self.assertEqual(InMemoryFactStore()._order.maxlen, 100_000)

    def test_default_retention_is_enforced_at_100_000(self) -> None:
        with SQLiteFactStore(self.path) as store:
            # Fill to the limit quickly through SQL, then append through the API.
            conn = sqlite3.connect(self.path)
            first = _fact()
            store.append(first)
            conn.execute(
                "WITH RECURSIVE n(value) AS (SELECT 1 UNION ALL SELECT value + 1 FROM n "
                "WHERE value < 99999) "
                "INSERT INTO sinmonto_facts (namespace, fact_id, entity_id, fact_type, "
                "timestamp, ts_approx, causality, payload) "
                "SELECT '', 'id-' || value, 'bulk', 't', '1', 1.0, "
                "'{\"t\":\"tuple\",\"v\":[]}', '{\"t\":\"dict\",\"v\":[]}' FROM n"
            )
            conn.execute("UPDATE sinmonto_fact_counts SET n = 100000 WHERE namespace = ''")
            conn.commit()
            conn.close()
            self.assertEqual(store.query("e1"), (first,))
            store.append(_fact("2"))  # the 100,001st fact evicts the oldest
            self.assertIsNone(store.get(first.fact_id))
            (count,) = sqlite3.connect(self.path).execute(
                "SELECT COUNT(*) FROM sinmonto_facts").fetchone()
            self.assertEqual(count, 100_000)

    def test_unlimited_retention(self) -> None:
        with SQLiteFactStore(self.path, max_facts=None) as store:
            for i in range(50):
                store.append(_fact(str(i)))
            self.assertEqual(len(store.query("e1")), 50)

    def test_constructor_validation(self) -> None:
        for kwargs in ({"max_facts": 0}, {"max_facts": True}, {"max_facts": 1.5},
                       {"max_age": Decimal(-1), "clock": ManualClock()},
                       {"max_age": Decimal("NaN"), "clock": ManualClock()},
                       {"max_age": 1.5, "clock": ManualClock()},
                       {"max_age": Decimal(1)}, {"journal_mode": "memory"},
                       {"busy_timeout": -1}):
            with self.subTest(kwargs):
                with self.assertRaises(ValueError):
                    SQLiteFactStore(self.path, **kwargs)
        with self.assertRaises(TypeError):
            SQLiteContextStore(self.path, namespace=None)

    def test_clock_returning_a_non_decimal_is_refused(self) -> None:
        class BadClock:
            def now(self):  # noqa: D401
                return 1.0

        with SQLiteFactStore(self.path, max_age=Decimal(1), clock=BadClock()) as store:
            with self.assertRaises(ValueError):
                store.append(_fact())

    # -- sharing and isolation -------------------------------------------------

    def test_both_stores_share_one_file(self) -> None:
        with SQLiteContextStore(self.path) as ctx, SQLiteFactStore(self.path) as facts:
            ctx.save(_ctx(1))
            fact = _fact()
            facts.append(fact)
            self.assertEqual(ctx.get_latest("e1").version, 1)
            self.assertEqual(facts.get(fact.fact_id), fact)

    def test_tables_coexist_with_application_tables(self) -> None:
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE app (x)")
        conn.execute("PRAGMA user_version = 42")
        conn.commit()
        conn.close()
        with SQLiteContextStore(self.path) as store:
            store.save(_ctx(1))
        conn = sqlite3.connect(self.path)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 42)
        conn.close()

    # -- errors ----------------------------------------------------------------

    def test_file_that_is_not_a_database(self) -> None:
        with open(self.path, "wb") as f:
            f.write(b"this is not a database" * 100)
        for cls in (SQLiteContextStore, SQLiteFactStore):
            with self.subTest(cls.__name__):
                with self.assertRaises(BackendError) as caught:
                    cls(self.path)
                self.assertIsInstance(caught.exception.__cause__, sqlite3.DatabaseError)

    def test_missing_directory(self) -> None:
        with self.assertRaises(BackendError) as caught:
            SQLiteContextStore(os.path.join(self.dir, "missing", "store.db"))
        self.assertIsInstance(caught.exception.__cause__, sqlite3.Error)

    def test_lock_held_elsewhere_times_out_as_backend_error(self) -> None:
        store = SQLiteContextStore(self.path, busy_timeout=0.2)
        other = sqlite3.connect(self.path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        try:
            with self.assertRaises(BackendError) as caught:
                store.save(_ctx(1))
            self.assertIsInstance(caught.exception.__cause__, sqlite3.OperationalError)
        finally:
            other.execute("ROLLBACK")
            other.close()
        store.save(_ctx(1))  # usable again once the lock is released
        self.assertEqual(store.get_latest("e1").version, 1)
        store.close()

    def test_open_waits_for_a_lock_held_while_switching_to_wal(self) -> None:
        # SQLite does not call its busy handler for the switch to WAL. Before
        # the retry, opening a file while another connection held the write
        # lock failed at once with "database is locked" (seen when several
        # processes opened the same new file together).
        other = sqlite3.connect(self.path, isolation_level=None,
                                check_same_thread=False)
        other.execute("CREATE TABLE application_table (x)")
        other.execute("BEGIN IMMEDIATE")
        release = threading.Timer(0.3, lambda: other.execute("ROLLBACK"))
        release.start()
        try:
            started = time.monotonic()
            store = SQLiteContextStore(self.path, busy_timeout=10)
            waited = time.monotonic() - started
        finally:
            release.join()
            other.close()
        self.assertGreaterEqual(waited, 0.2)
        store.save(_ctx(1))
        self.assertEqual(store.get_latest("e1").version, 1)
        store.close()
        check = sqlite3.connect(self.path)
        try:
            self.assertEqual(check.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        finally:
            check.close()

    def test_open_gives_up_after_busy_timeout_while_switching_to_wal(self) -> None:
        other = sqlite3.connect(self.path, isolation_level=None)
        other.execute("CREATE TABLE application_table (x)")
        other.execute("BEGIN IMMEDIATE")
        try:
            started = time.monotonic()
            with self.assertRaises(BackendError) as caught:
                SQLiteFactStore(self.path, busy_timeout=0.3)
            elapsed = time.monotonic() - started
            self.assertIsInstance(caught.exception.__cause__, sqlite3.OperationalError)
        finally:
            other.execute("ROLLBACK")
            other.close()
        self.assertGreaterEqual(elapsed, 0.25)
        self.assertLess(elapsed, 5)

    def test_newer_schema_version_is_refused(self) -> None:
        SQLiteContextStore(self.path).close()
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE sinmonto_meta SET value = ? WHERE key = 'schema_version'",
                     (str(SCHEMA_VERSION + 1),))
        conn.commit()
        conn.close()
        with self.assertRaises(BackendError) as caught:
            SQLiteFactStore(self.path)
        self.assertIn("schema version", str(caught.exception))

    def test_corrupted_row_is_a_backend_error(self) -> None:
        with SQLiteContextStore(self.path) as store, SQLiteFactStore(self.path) as facts:
            store.save(_ctx(1, {"n": 1}))
            fact = _fact()
            facts.append(fact)
            conn = sqlite3.connect(self.path)
            conn.execute("UPDATE sinmonto_contexts SET vals = '{\"t\":\"evil\",\"v\":0}'")
            conn.execute("UPDATE sinmonto_facts SET payload = 'not json'")
            conn.commit()
            conn.close()
            for call in (lambda: store.get_latest("e1"), lambda: facts.get(fact.fact_id),
                         lambda: facts.query("e1")):
                with self.assertRaises(BackendError) as caught:
                    call()
                self.assertIsNotNone(caught.exception.__cause__)

    def test_closed_store_raises_backend_error(self) -> None:
        store = SQLiteContextStore(self.path)
        store.close()
        store.close()  # idempotent
        with self.assertRaises(BackendError):
            store.get_latest("e1")

    def test_stale_context_error_is_not_wrapped(self) -> None:
        with SQLiteContextStore(self.path) as store:
            store.save(_ctx(2))
            with self.assertRaises(StaleContextError) as caught:
                store.save(_ctx(2))
            self.assertNotIsInstance(caught.exception, BackendError)

    def test_nan_timestamp_is_kept_unbounded_and_never_expires(self) -> None:
        clock = ManualClock(Decimal(100))
        with SQLiteFactStore(self.path, max_age=Decimal(1), clock=clock) as store:
            nan = _fact("NaN")
            store.append(nan)
            store.append(_fact("100"))
            def ids(facts: tuple) -> list:  # Decimal NaN != NaN: compare ids
                return [f.fact_id for f in facts]

            self.assertIn(nan.fact_id, ids(store.query("e1")))
            self.assertNotIn(nan.fact_id, ids(store.query("e1", since=Decimal(0))))
            self.assertNotIn(nan.fact_id, ids(store.query("e1", until=Decimal(1000))))
            clock.set(Decimal(10_000))
            store.append(_fact("10000"))
            self.assertIsNotNone(store.get(nan.fact_id))
            self.assertIn(nan.fact_id, ids(store.query("e1")))

    def test_invalid_identity_fields_are_refused(self) -> None:
        with SQLiteContextStore(self.path) as store:
            for bad in (FrozenContext("e1", 2**63, {}, (), Decimal(1)),
                        FrozenContext("e1", True, {}, (), Decimal(1)),
                        FrozenContext("e1", 1, {}, (), 1.0),
                        FrozenContext(1, 1, {}, (), Decimal(1))):
                with self.subTest(bad):
                    with self.assertRaises(UnsupportedValueError):
                        store.save(bad)
            with self.assertRaises(TypeError):
                store.save({"entity_id": "e1"})  # type: ignore[arg-type]
        with SQLiteFactStore(self.path) as facts:
            with self.assertRaises(UnsupportedValueError):
                facts.append(Fact(uuid4(), "e1", "t", {}, 1.5))  # type: ignore[arg-type]
            self.assertIsNone(facts.get("not-a-uuid"))  # type: ignore[arg-type]
            with self.assertRaises(TypeError):
                facts.query("e1", since=1.5)  # type: ignore[arg-type]
            self.assertEqual(facts.query("e1", since=0, until=10), ())


if __name__ == "__main__":
    unittest.main()

"""Behaviour specific to SQLite: errors, defaults, configuration."""

from __future__ import annotations

import contextlib
import decimal
import io
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from decimal import Decimal
from uuid import UUID, uuid4

import _support  # noqa: F401
from sinmonto import (
    BackendError,
    Fact,
    FrozenContext,
    InMemoryFactStore,
    ManualClock,
    StaleContextError,
    codec,
)
from sinmonto_conformance import assert_typed_equal, rich_values

from sinmonto_sqlite import (
    SCHEMA_VERSION,
    SQLiteContextStore,
    SQLiteFactStore,
    UnreadableRow,
    verify,
)
from sinmonto_sqlite.__main__ import main as cli_main

SECRET = "SECRET-VALUE-8f3a"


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
                       {"busy_timeout": -1}, {"busy_timeout": float("nan")},
                       {"busy_timeout": float("inf")}):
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

    # -- stored form ---------------------------------------------------------

    def test_stored_text_is_canonical_format_1(self) -> None:
        values = rich_values()
        with SQLiteContextStore(self.path) as store, SQLiteFactStore(self.path) as facts:
            ctx = FrozenContext("e1", 1, values, (UUID(int=5),), Decimal("1E+3"))
            store.save(ctx)
            fact = Fact(UUID(int=7), "e1", "t", values, Decimal("2.50"), (UUID(int=5),))
            facts.append(fact)
        conn = sqlite3.connect(self.path)
        try:
            row = conn.execute("SELECT timestamp, causality, vals FROM sinmonto_contexts"
                               ).fetchone()
            self.assertEqual(row, ("1E+3", codec.encode(ctx.causality),
                                   codec.encode(ctx.values)))
            row = conn.execute("SELECT timestamp, causality, payload FROM sinmonto_facts"
                               ).fetchone()
            self.assertEqual(row, ("2.50", codec.encode(fact.causality),
                                   codec.encode(fact.payload)))
        finally:
            conn.close()

    def test_stored_text_does_not_depend_on_the_decimal_context(self) -> None:
        with decimal.localcontext() as dctx:
            dctx.capitals = 0
            dctx.prec = 3
            with SQLiteContextStore(self.path) as store:
                store.save(FrozenContext("e1", 1, {"d": Decimal("1E+3")}, (),
                                         Decimal("15E+8")))
        conn = sqlite3.connect(self.path)
        try:
            self.assertEqual(conn.execute("SELECT timestamp, vals FROM sinmonto_contexts"
                                          ).fetchone(),
                             ("1.5E+9",
                              '{"t":"dict","v":[["d",{"t":"decimal","v":"1E+3"}]]}'))
        finally:
            conn.close()

    def test_identifier_without_utf8_form_is_stored_as_a_blob(self) -> None:
        with SQLiteContextStore(self.path, namespace="ns\udc80") as store:
            for entity in ("plain", "é", "\ud800"):
                store.save(FrozenContext(entity, 1, {}, (), Decimal(1)))
            self.assertEqual(store.get_latest("\ud800").entity_id, "\ud800")
        conn = sqlite3.connect(self.path)
        try:
            kinds = conn.execute("SELECT typeof(namespace), typeof(entity_id) "
                                 "FROM sinmonto_contexts ORDER BY rowid").fetchall()
        finally:
            conn.close()
        self.assertEqual(kinds, [("blob", "text"), ("blob", "text"), ("blob", "blob")])

    # -- rows written by sinmonto-sqlite 0.1 -------------------------------------

    def _insert_context(self, entity: object, version: object, timestamp: object,
                        vals: str, causality: str = '{"t":"tuple","v":[]}',
                        namespace: object = "") -> None:
        conn = sqlite3.connect(self.path)
        conn.execute("INSERT INTO sinmonto_contexts VALUES (?, ?, ?, ?, ?, ?)",
                     (namespace, entity, version, timestamp, causality, vals))
        conn.commit()
        conn.close()

    def _insert_fact(self, fact_id: str, entity: str, timestamp: str, payload: str,
                     ts_approx: object = 1.0) -> None:
        conn = sqlite3.connect(self.path)
        conn.execute("INSERT INTO sinmonto_facts (namespace, fact_id, entity_id, fact_type, "
                     "timestamp, ts_approx, causality, payload) "
                     "VALUES ('', ?, ?, 't', ?, ?, '{\"t\":\"tuple\",\"v\":[]}', ?)",
                     (fact_id, entity, timestamp, ts_approx, payload))
        conn.commit()
        conn.close()

    def test_rows_written_by_0_1_are_read(self) -> None:
        # The format of 0.1 is format 1; a 0.1 writer whose thread had
        # capitals = 0 wrote "1e+3" for a decimal: such rows are read too.
        SQLiteContextStore(self.path).close()
        self._insert_context(
            "legacy", 4, "12.5",
            '{"t":"dict","v":[["n",{"t":"decimal","v":"1e+3"}],'
            '["s",{"t":"set","v":[1,2]}],["t",{"t":"tuple","v":[1,"a"]}],'
            '["txt","{\\"t\\":\\"decimal\\",\\"v\\":\\"1e+3\\"}"]]}')
        self._insert_fact(str(UUID(int=9)), "legacy", "3",
                          '{"t":"dict","v":[["d",{"t":"decimal","v":"-2.5e-7"}]]}', 3.0)
        with SQLiteContextStore(self.path) as store, SQLiteFactStore(self.path) as facts:
            ctx = store.get_latest("legacy")
            assert_typed_equal(self, dict(ctx.values), {
                "n": Decimal("1E+3"), "s": {1, 2}, "t": (1, "a"),
                "txt": '{"t":"decimal","v":"1e+3"}',  # a string stays a string
            })
            self.assertEqual((ctx.version, ctx.timestamp), (4, Decimal("12.5")))
            fact = facts.get(UUID(int=9))
            assert_typed_equal(self, fact.payload["d"], Decimal("-2.5E-7"))
            self.assertEqual(facts.query("legacy", since=3, until=3), (fact,))
            # saved again, the row is in canonical form
            store.save(FrozenContext("legacy", 5, ctx.values, (), Decimal(13)))
        self.assertEqual(verify(self.path), ())

    def test_rows_that_0_2_refuses_are_reported_never_skipped(self) -> None:
        SQLiteContextStore(self.path).close()
        ok_vals = '{"t":"dict","v":[]}'
        self._insert_context("nan-time", 1, "NaN", ok_vals)
        self._insert_context("zero-version", 0, "1", ok_vals)
        self._insert_context("", 1, "1", ok_vals)
        self._insert_context("nan-in-set", 1, "1",
                             '{"t":"dict","v":[["s",{"t":"set","v":[{"t":"float","v":"nan"}]}]]}')
        self._insert_context("secret", 1, "1",
                             '{"t":"dict","v":[["k","' + SECRET + '"],["bad",{"t":"evil","v":0}]]}')
        self._insert_context("fine", 1, "1", ok_vals)
        # as 0.1 wrote them: a NaN timestamp has no approximation (NULL), an
        # infinite one is approximated by an infinite float
        self._insert_fact(str(UUID(int=1)), "e1", "NaN", '{"t":"dict","v":[]}', None)
        self._insert_fact(str(UUID(int=2)), "e2", "Infinity", '{"t":"dict","v":[]}',
                          float("inf"))
        self._insert_fact("not-a-uuid", "e1", "1", '{"t":"dict","v":[]}')
        self._insert_fact(str(UUID(int=3)), "e1", "1", '{"t":"dict","v":[]}')
        with SQLiteContextStore(self.path) as store, SQLiteFactStore(self.path) as facts:
            for entity in ("nan-time", "zero-version", "nan-in-set", "secret"):
                with self.subTest(entity):
                    with self.assertRaises(BackendError) as caught:
                        store.get_latest(entity)
                    message = str(caught.exception)
                    self.assertIn(repr(entity), message)
                    self.assertIn("python -m sinmonto_sqlite verify", message)
                    self.assertNotIn(SECRET, message)
                    self.assertIsNotNone(caught.exception.__cause__)
            self.assertEqual(store.get_latest("fine").version, 1)
            # never a silent partial answer, whatever the bounds
            for bounds in ({}, {"since": 0}, {"until": 0}, {"since": 5, "until": 6}):
                with self.subTest(bounds=bounds), self.assertRaises(BackendError):
                    facts.query("e1", **bounds)
            with self.assertRaises(BackendError):
                facts.query("e2", since=0)
            # an infinite timestamp is after every finite bound
            self.assertEqual(facts.query("e2", until=10**9), ())
            for fact_id in (UUID(int=1), UUID(int=2)):
                with self.assertRaises(BackendError):
                    facts.get(fact_id)
            self.assertEqual(facts.get(UUID(int=3)).fact_id, UUID(int=3))
        problems = verify(self.path)
        self.assertEqual(sorted((p.table, p.key) for p in problems), [
            ("contexts", ""), ("contexts", "nan-in-set"), ("contexts", "nan-time"),
            ("contexts", "secret"), ("contexts", "zero-version"),
            ("facts", "00000000-0000-0000-0000-000000000001"),
            ("facts", "00000000-0000-0000-0000-000000000002"), ("facts", "not-a-uuid"),
        ])
        self.assertTrue(all(isinstance(p, UnreadableRow) and p.namespace == ""
                            for p in problems))
        self.assertFalse(any(SECRET in p.reason for p in problems))

    # -- verify ---------------------------------------------------------------

    def test_verify_reads_without_writing(self) -> None:
        with SQLiteContextStore(self.path) as store, SQLiteFactStore(self.path) as facts:
            store.save(FrozenContext("e1", 1, rich_values(), (), Decimal(1)))
            facts.append(_fact())
        before = {name: os.path.getmtime(os.path.join(self.dir, name))
                  for name in os.listdir(self.dir)}
        with open(self.path, "rb") as f:
            content = f.read()
        self.assertEqual(verify(self.path), ())
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), content)
        self.assertEqual({name: os.path.getmtime(os.path.join(self.dir, name))
                          for name in os.listdir(self.dir) if name in before}, before)

    def test_verify_command_exit_codes(self) -> None:
        def run(*argv: str) -> tuple[int, str, str]:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli_main(list(argv))
            return code, out.getvalue(), err.getvalue()

        SQLiteContextStore(self.path).close()
        self.assertEqual(run("verify", self.path)[0], 0)
        self._insert_context("nan-time", 1, "NaN", '{"t":"dict","v":[]}')
        code, out, err = run("verify", self.path)
        self.assertEqual(code, 1)
        self.assertIn("contexts\tnamespace=''\tkey='nan-time'\t", out)
        self.assertIn("1 row(s) cannot be read back", err)
        self.assertEqual(run("verify", os.path.join(self.dir, "missing.db"))[0], 2)
        other = os.path.join(self.dir, "other.db")
        sqlite3.connect(other).execute("CREATE TABLE x (y)").connection.close()
        code, _, err = run("verify", other)
        self.assertEqual(code, 2)
        self.assertIn("not a sinmonto-sqlite database", err)

    def test_verify_refuses_a_newer_schema(self) -> None:
        SQLiteContextStore(self.path).close()
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE sinmonto_meta SET value = '2' WHERE key = 'schema_version'")
        conn.commit()
        conn.close()
        with self.assertRaises(BackendError) as caught:
            verify(self.path)
        self.assertIn("schema version", str(caught.exception))

    # -- limits and arguments -----------------------------------------------------

    def test_version_above_64_bits_is_refused_and_nothing_is_written(self) -> None:
        with SQLiteContextStore(self.path) as store:
            ok = FrozenContext("e1", 1, {}, (), Decimal(1))
            with self.assertRaises(BackendError) as caught:
                store.save_all([ok, FrozenContext("e2", 2**63, {}, (), Decimal(1))])
            self.assertIn("2**63 - 1", str(caught.exception))
            self.assertIsNone(store.get_latest("e1"))
            store.save(FrozenContext("e2", 2**63 - 1, {}, (), Decimal(1)))
            self.assertEqual(store.get_latest("e2").version, 2**63 - 1)

    def test_invalid_arguments(self) -> None:
        with SQLiteContextStore(self.path) as store:
            with self.assertRaises(TypeError):
                store.save({"entity_id": "e1"})  # type: ignore[arg-type]
            self.assertIsNone(store.get_latest(1))  # type: ignore[arg-type]
        with SQLiteFactStore(self.path) as facts:
            with self.assertRaises(TypeError):
                facts.append({"fact_id": 1})  # type: ignore[arg-type]
            self.assertIsNone(facts.get("not-a-uuid"))  # type: ignore[arg-type]
            self.assertEqual(facts.query(1), ())  # type: ignore[arg-type]

    @unittest.skipUnless(os.name == "posix", "file modes are POSIX")
    def test_a_new_database_file_is_private_to_its_owner(self) -> None:
        old_umask = os.umask(0o022)
        self.addCleanup(os.umask, old_umask)
        with SQLiteContextStore(self.path) as store:
            store.save(_ctx(1))
            for name in os.listdir(self.dir):  # the database and its WAL files
                with self.subTest(name):
                    mode = os.stat(os.path.join(self.dir, name)).st_mode & 0o777
                    self.assertEqual(mode, 0o600)
        existing = os.path.join(self.dir, "existing.db")
        open(existing, "wb").close()
        os.chmod(existing, 0o640)
        SQLiteFactStore(existing).close()
        self.assertEqual(os.stat(existing).st_mode & 0o777, 0o640)  # left as it is
        cwd = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, cwd)
        before = set(os.listdir("."))
        for path in (":memory:", ""):  # no file
            SQLiteContextStore(path).close()
        self.assertEqual(set(os.listdir(".")), before)

    def test_fact_count_is_recomputed_at_opening(self) -> None:
        with SQLiteFactStore(self.path, max_facts=3) as store:
            facts = [_fact(str(i)) for i in range(3)]
            for f in facts:
                store.append(f)
        conn = sqlite3.connect(self.path)
        conn.execute("DELETE FROM sinmonto_facts WHERE fact_id = ?", (str(facts[0].fact_id),))
        conn.commit()
        conn.close()
        with SQLiteFactStore(self.path, max_facts=3) as store:
            store.append(_fact("3"))  # 3 facts: nothing is evicted
            self.assertEqual(len(store.query("e1")), 3)
            self.assertIsNotNone(store.get(facts[1].fact_id))


if __name__ == "__main__":
    unittest.main()

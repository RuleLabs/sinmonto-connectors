"""The conformance test mixins. See the package docstring."""

from __future__ import annotations

import dataclasses
import decimal
import multiprocessing
import threading
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable
from uuid import UUID, uuid4, uuid5

from sinmonto import (
    BackendError,
    ContextStore,
    DecisionEngine,
    Effect,
    Fact,
    FactStore,
    Field,
    FrozenContext,
    InMemoryContextStore,
    InMemoryFactStore,
    ManualClock,
    Signal,
    StaleContextError,
    rule,
)

from ._compare import assert_typed_equal

_FIXED_UUID = UUID("12345678-1234-5678-1234-567812345678")


def _nested(depth: int) -> Any:
    value: Any = "leaf"
    for _ in range(depth):
        value = [value]
    return value


def rich_values() -> dict[Any, Any]:
    """A mapping with every type of the sinmonto value universe and edge
    cases, nested at most 100 container levels deep in total (the core's
    limit)."""
    reused = Fact(uuid4(), "e", "t", {"s": {"r1", "r2"}}, Decimal(0)).payload["s"]
    return {
        "none": None,
        "true": True,
        "false": False,
        "zero": 0,
        "neg": -7,
        "big": 2**80,
        "float": 2.5,
        "negzero": -0.0,
        "tiny": 5e-324,
        "nan": float("nan"),
        "inf": float("inf"),
        "ninf": float("-inf"),
        "str": "héllo ✓ \U0001f600",
        "empty": "",
        "surrogate": "\ud800",
        "bytes": b"\x00\xffbin",
        "empty_bytes": b"",
        "decimal": Decimal("1.20"),
        "dec_exp": Decimal("1E+3"),
        "dec_neg_zero": Decimal("-0.00"),
        "dec_nan": Decimal("NaN"),
        "dec_inf": Decimal("-Infinity"),
        "uuid": _FIXED_UUID,
        "list": [1, [2, [3]], []],
        "tuple": (1, (2, "x"), ()),
        "set": {1, "a", Decimal("1.5"), (1, 2)},
        "empty_set": set(),
        "frozenset": frozenset({"a", "b"}),
        "set_in_list": [{"x"}, frozenset({"y"})],
        "ordered": {"b": 1, "a": 2, "c": 3},
        1: "int key",
        False: "bool key",
        None: "none key",
        2.5: "float key",
        Decimal("7.25"): "decimal key",
        b"k": "bytes key",
        (1, "t"): "tuple key",
        frozenset({1}): "frozenset key",
        _FIXED_UUID: "uuid key",
        "deep": _nested(99),
        "date": date(2026, 12, 11),
        "date_min": date(1, 1, 1),
        "utc": datetime(2026, 12, 11, 10, 30, tzinfo=timezone.utc),
        "offset": datetime(2026, 12, 11, 10, 30, 0, 123456,
                           tzinfo=timezone(timedelta(hours=5, minutes=30))),
        "offset_seconds": datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=-1, seconds=-5))),
        date(2000, 1, 1): "date key",
        datetime(2000, 1, 1, tzinfo=timezone.utc): "datetime key",
        "\udc80": "lone surrogate key",
        "nul\x00key": "NUL in a key",
        "big_bound": 2**2000 - 1,
        "dec_snan": Decimal("sNaN7"),
        "dec_big_exp": Decimal("1E+999999"),
        "reused_set": {reused: "a set read from a payload, used as a key"},
        "set_of_reused": {reused},
    }


def _ctx(entity_id: str, version: int, values: dict | None = None,
         timestamp: str = "1") -> FrozenContext:
    return FrozenContext(
        entity_id=entity_id,
        version=version,
        values=values if values is not None else {},
        causality=(),
        timestamp=Decimal(timestamp),
    )


def _fact(entity_id: str = "e1", ts: str = "1", payload: dict | None = None,
          fact_id: UUID | None = None) -> Fact:
    return Fact(
        fact_id=fact_id or uuid4(),
        entity_id=entity_id,
        fact_type="observed",
        _payload=payload if payload is not None else {"k": 1},
        timestamp=Decimal(ts),
        causality=(),
    )


#: Identifiers that a store must keep exactly, each distinct from the others.
#: They catch what a backend commonly does to text: cut it at a NUL, fold
#: case or accents, ignore a trailing space, normalize Unicode (NFC), replace
#: a lone surrogate (it has no UTF-8 form) with "?" or drop it, and join a
#: surrogate pair written as two code points into one character.
ODD_IDENTIFIERS = (
    "é-ü-\U0001f600",
    "a", "a\x00b", "A", "a ",
    "e", "\u00e9", "e\u0301",
    "?", "\ud800", "\udfff", "x", "x\udcff",
    "\ud83d\ude00",
)


_T0 = Decimal("1767225600")
_PLUS_TWO = timezone(timedelta(hours=2))


def cascade_engine(context_store: ContextStore | None = None,
                   fact_store: FactStore | None = None) -> DecisionEngine:
    """An engine whose cascade crosses three entities (an order reserves
    stock, low stock alerts operations) and writes sets, frozensets, a set
    read from a payload used as a key, dates, datetimes with an offset,
    Decimals, tuples and lists into the contexts."""
    engine = DecisionEngine(
        clock=ManualClock(_T0),
        context_store=context_store if context_store is not None else InMemoryContextStore(),
        fact_store=fact_store if fact_store is not None else InMemoryFactStore(),
    )

    @rule(name="order_placed", priority=10, on={"order"}, condition=Field("qty") > 0,
          engine=engine)
    def order_placed(ctx: Any, fact: Fact) -> Any:
        skus = ctx.get("skus", set())
        skus.add(fact.payload["sku"])
        derived = Fact(uuid5(fact.fact_id, "reserve"), "warehouse", "reserve",
                       {"qty": fact.payload["qty"], "sku": fact.payload["sku"]},
                       fact.timestamp, (fact.fact_id,))
        return [
            {"orders": ctx.get("orders", 0) + 1, "skus": skus, "last_day": fact.payload["day"],
             "by_tags": {fact.payload["tags"]: fact.payload["qty"]}},
            Signal(uuid5(fact.fact_id, "reserve-signal"), derived, "reserve", fact.timestamp),
        ]

    @rule(name="reserve_stock", priority=5, on={"reserve"}, engine=engine)
    def reserve_stock(ctx: Any, fact: Fact) -> Any:
        sku = fact.payload["sku"]
        stock = dict(ctx.get("stock", {"A": Decimal("3.0"), "B": Decimal("1")}))
        stock[sku] -= fact.payload["qty"]
        out: list[Any] = [{"stock": stock,
                           "history": ctx.get("history", []) + [(sku, fact.payload["qty"])]}]
        if stock[sku] < 1:
            alert = Fact(uuid5(fact.fact_id, "alert"), "ops", "low_stock",
                         {"sku": sku, "left": stock[sku],
                          "at": datetime(2026, 1, 1, 8, 0, tzinfo=_PLUS_TWO)},
                         fact.timestamp, (fact.fact_id,))
            out.append(Signal(uuid5(fact.fact_id, "alert-signal"), alert, "low_stock",
                              fact.timestamp))
        return out

    @rule(name="alert_ops", on={"low_stock"}, condition=Field("left") < 1, engine=engine)
    def alert_ops(ctx: Any, fact: Fact) -> Any:
        alerts = list(ctx.get("alerts", [])) + [fact.payload["sku"]]
        return [Effect("NOTIFY", {"sku": fact.payload["sku"], "at": fact.payload["at"]},
                       "alert_ops"),
                {"alerts": alerts, "alerted": frozenset(alerts), "when": fact.payload["at"]}]

    engine.compile()
    return engine


def cascade_signals() -> list[Signal]:
    """Signals for ``cascade_engine``: five orders of one customer."""
    rows = [("A", 1, {"x"}), ("B", 1, {"y", "z"}), ("A", 2, {"x"}), ("A", 0, set()),
            ("B", 1, {"y"})]
    out = []
    for i, (sku, qty, tags) in enumerate(rows):
        fact = Fact(UUID(int=i + 1), "customer-1", "order",
                    {"sku": sku, "qty": qty, "tags": tags, "day": date(2026, 12, i + 1)}, _T0)
        out.append(Signal(UUID(int=100 + i), fact, "order", _T0))
    return out


CASCADE_ENTITIES = ("customer-1", "warehouse", "ops")


class _Base:
    capabilities: frozenset[str] = frozenset()

    def _require(self, capability: str) -> None:
        if capability not in self.capabilities:
            self.skipTest(f"store does not declare the {capability!r} capability")  # type: ignore[attr-defined]

    def process_factory(self) -> tuple[Callable[..., Any], tuple, dict]:
        """For ``"multiprocess"``: a picklable top-level callable and its
        arguments, which open the same store in another process."""
        raise NotImplementedError


# ---------------------------------------------------------------------------
# ContextStore
# ---------------------------------------------------------------------------


def _process_save_race(factory: Callable[..., Any], args: tuple, kwargs: dict,
                       barrier: Any, rounds: int, results: Any, worker: int) -> None:
    store = factory(*args, **kwargs)
    try:
        for r in range(rounds):
            barrier.wait(timeout=60)
            try:
                store.save(_ctx(f"race-{r}", 1, {"worker": worker}))
                results.put((r, worker, "saved"))
            except StaleContextError:
                results.put((r, worker, "stale"))
            except Exception as exc:  # reported to the parent
                results.put((r, worker, f"error: {type(exc).__name__}: {exc}"))
    finally:
        close = getattr(store, "close", None)
        if close:
            close()


def _process_save_all_race(factory: Callable[..., Any], args: tuple, kwargs: dict,
                           barrier: Any, rounds: int, results: Any, worker: int) -> None:
    store = factory(*args, **kwargs)
    try:
        for r in range(rounds):
            barrier.wait(timeout=60)
            try:
                store.save_all(_pair(r, worker))
                results.put((r, worker, "saved"))
            except StaleContextError:
                results.put((r, worker, "stale"))
            except Exception as exc:  # reported to the parent
                results.put((r, worker, f"error: {type(exc).__name__}: {exc}"))
    finally:
        close = getattr(store, "close", None)
        if close:
            close()


def _pair(r: int, worker: int) -> list[FrozenContext]:
    """The contexts of one evaluation that touches two entities. Workers of
    a round overlap on one entity only when the round is even, so that both
    shapes of conflict are raced."""
    second = f"pair-{r}-b" if r % 2 == 0 else f"pair-{r}-b-{worker}"
    return [_ctx(f"pair-{r}-a", 1, {"worker": worker}), _ctx(second, 1, {"worker": worker})]


class ContextStoreConformance(_Base):
    """Mixin for ``unittest.TestCase``: the ``ContextStore`` contract."""

    def make_context_store(self, **options: Any) -> ContextStore:
        raise NotImplementedError

    def reopen_context_store(self, store: ContextStore) -> ContextStore:
        """For ``"persistent"``: close ``store`` and open the same data again."""
        raise NotImplementedError

    def make_broken_context_store(self) -> ContextStore:
        """For ``"backend_errors"``: a store whose backend fails."""
        raise NotImplementedError

    # -- basic contract ------------------------------------------------------

    def test_ctx_unknown_entity_returns_none(self) -> None:
        store = self.make_context_store()
        self.assertIsNone(store.get_latest("nobody"))

    def test_ctx_save_then_get_latest(self) -> None:
        store = self.make_context_store()
        saved = FrozenContext(
            entity_id="e1", version=1, values={"n": 1, "tags": ["a"]},
            causality=(uuid4(), uuid4()), timestamp=Decimal("12.5"),
        )
        store.save(saved)
        got = store.get_latest("e1")
        self.assertEqual(got, saved)
        assert_typed_equal(self, got, saved)

    def test_ctx_higher_version_replaces(self) -> None:
        store = self.make_context_store()
        store.save(_ctx("e1", 1, {"n": 1}))
        store.save(_ctx("e1", 2, {"n": 2}))
        got = store.get_latest("e1")
        self.assertEqual((got.version, dict(got.values)), (2, {"n": 2}))

    def test_ctx_non_consecutive_versions_are_accepted(self) -> None:
        store = self.make_context_store()
        store.save(_ctx("e1", 1))
        store.save(_ctx("e1", 5))
        self.assertEqual(store.get_latest("e1").version, 5)

    def test_ctx_equal_version_is_stale(self) -> None:
        store = self.make_context_store()
        store.save(_ctx("e1", 3, {"n": "first"}))
        with self.assertRaises(StaleContextError) as caught:
            store.save(_ctx("e1", 3, {"n": "second"}))
        err = caught.exception
        self.assertIs(type(err), StaleContextError)  # never wrapped
        self.assertEqual((err.entity_id, err.stored_version, err.received_version),
                         ("e1", 3, 3))
        self.assertEqual(dict(store.get_latest("e1").values), {"n": "first"})

    def test_ctx_lower_version_is_stale(self) -> None:
        store = self.make_context_store()
        store.save(_ctx("e1", 4))
        with self.assertRaises(StaleContextError) as caught:
            store.save(_ctx("e1", 2))
        self.assertEqual((caught.exception.stored_version,
                          caught.exception.received_version), (4, 2))
        self.assertEqual(store.get_latest("e1").version, 4)

    def test_ctx_entities_are_isolated(self) -> None:
        store = self.make_context_store()
        store.save(_ctx("a", 1, {"who": "a"}))
        store.save(_ctx("b", 7, {"who": "b"}))
        self.assertEqual(dict(store.get_latest("a").values), {"who": "a"})
        self.assertEqual(store.get_latest("b").version, 7)

    # -- type fidelity -------------------------------------------------------

    def test_ctx_type_fidelity(self) -> None:
        store = self.make_context_store()
        saved = FrozenContext(
            entity_id="e1", version=1, values=rich_values(),
            causality=(_FIXED_UUID, uuid4()), timestamp=Decimal("1.500"),
        )
        store.save(saved)
        assert_typed_equal(self, store.get_latest("e1"), saved)

    def test_ctx_engine_sees_a_set_again_after_reload(self) -> None:
        # core-spec.md section 6: a frozen set becomes a set again when the
        # engine thaws the context; a frozenset stays a frozenset.
        store = self.make_context_store()
        engine = DecisionEngine(clock=ManualClock(Decimal(1)), context_store=store)
        seen: list[tuple[str, str]] = []

        @rule(name="track", engine=engine)
        def track(ctx: Any, fact: Any) -> Any:
            tags, frozen = ctx.get("tags"), ctx.get("frozen")
            if tags is None:
                return {"tags": {"a"}, "frozen": frozenset({"z"})}
            seen.append((type(tags).__name__, type(frozen).__name__))
            tags.add("b")
            return {"tags": tags}

        engine.compile()
        for _ in range(2):
            engine.evaluate(Signal(uuid4(), None, "tick", Decimal(1), entity_id="e1"))
        self.assertEqual(seen, [("set", "frozenset")])
        self.assertEqual(set(store.get_latest("e1").values["tags"]), {"a", "b"})

    def test_ctx_odd_identifiers_are_kept_exactly(self) -> None:
        store = self.make_context_store()
        for i, entity in enumerate(ODD_IDENTIFIERS):
            store.save(_ctx(entity, i + 1, {"i": i}))
        for i, entity in enumerate(ODD_IDENTIFIERS):
            with self.subTest(entity=entity):
                got = store.get_latest(entity)
                self.assertEqual((got.entity_id, got.version, dict(got.values)),
                                 (entity, i + 1, {"i": i}))
        self.assertIsNone(store.get_latest("\U0001f600"))  # not "\ud83d\ude00"

    # -- save_all: the contexts of one evaluation, all or nothing ----------------

    def test_ctx_save_all_saves_every_context(self) -> None:
        store = self.make_context_store()
        store.save_all([_ctx("a", 1, {"n": "a"}), _ctx("b", 4, {"n": "b"}),
                        _ctx("c", 1, {"n": "c"})])
        self.assertEqual([(store.get_latest(e).version, dict(store.get_latest(e).values))
                          for e in "abc"], [(1, {"n": "a"}), (4, {"n": "b"}), (1, {"n": "c"})])
        store.save_all((_ctx("a", 2), _ctx("b", 5)))  # any sequence
        self.assertEqual((store.get_latest("a").version, store.get_latest("b").version), (2, 5))

    def test_ctx_save_all_is_all_or_nothing(self) -> None:
        store = self.make_context_store()
        store.save_all([_ctx("a", 1, {"n": "a1"}), _ctx("b", 3, {"n": "b3"})])
        for later in ([_ctx("a", 2), _ctx("b", 2)], [_ctx("b", 3), _ctx("a", 2)]):
            with self.subTest([c.entity_id for c in later]):
                with self.assertRaises(StaleContextError) as caught:
                    store.save_all(later + [_ctx("new", 1)])
                err = caught.exception
                self.assertIs(type(err), StaleContextError)  # never wrapped
                self.assertEqual((err.entity_id, err.stored_version), ("b", 3))
                self.assertEqual(dict(store.get_latest("a").values), {"n": "a1"})
                self.assertEqual(store.get_latest("a").version, 1)
                self.assertIsNone(store.get_latest("new"))

    def test_ctx_save_all_refuses_two_contexts_of_one_entity(self) -> None:
        store = self.make_context_store()
        with self.assertRaises(ValueError):
            store.save_all([_ctx("a", 1), _ctx("b", 1), _ctx("a", 2)])
        self.assertIsNone(store.get_latest("a"))
        self.assertIsNone(store.get_latest("b"))

    def test_ctx_save_all_refuses_other_objects(self) -> None:
        store = self.make_context_store()
        for bad in ([_ctx("a", 1), {"entity_id": "b"}], [_ctx("a", 1), None]):
            with self.assertRaises(TypeError):
                store.save_all(bad)  # type: ignore[list-item]
        self.assertIsNone(store.get_latest("a"))

    def test_ctx_save_all_of_nothing_writes_nothing(self) -> None:
        store = self.make_context_store()
        store.save_all([])
        store.save_all(())
        self.assertIsNone(store.get_latest("a"))

    def test_ctx_threads_racing_on_save_all_one_wins_whole(self) -> None:
        store = self.make_context_store()
        workers, rounds = 8, 20
        barrier = threading.Barrier(workers)
        outcomes: list[tuple[int, int, str]] = []
        lock = threading.Lock()

        def work(worker: int) -> None:
            for r in range(rounds):
                barrier.wait(timeout=60)
                try:
                    store.save_all(_pair(r, worker))
                    result = "saved"
                except StaleContextError:
                    result = "stale"
                with lock:
                    outcomes.append((r, worker, result))

        threads = [threading.Thread(target=work, args=(w,)) for w in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=120)
        self._check_pair_race(store, outcomes, workers, rounds)

    def test_ctx_processes_racing_on_save_all_one_wins_whole(self) -> None:
        self._require("multiprocess")
        factory, args, kwargs = self.process_factory()
        mp = multiprocessing.get_context("spawn")
        workers, rounds = 4, 20
        barrier = mp.Barrier(workers)
        results = mp.Queue()
        procs = [
            mp.Process(target=_process_save_all_race,
                       args=(factory, args, kwargs, barrier, rounds, results, w))
            for w in range(workers)
        ]
        for p in procs:
            p.start()
        outcomes = [results.get(timeout=120) for _ in range(workers * rounds)]
        for p in procs:
            p.join(timeout=60)
            self.assertEqual(p.exitcode, 0)
        store = self.make_context_store()
        self._check_pair_race(store, outcomes, workers, rounds)

    def _check_pair_race(self, store: ContextStore, outcomes: list, workers: int,
                         rounds: int) -> None:
        errors = [o for o in outcomes if o[2] not in ("saved", "stale")]
        self.assertEqual(errors, [])
        self.assertEqual(len(outcomes), workers * rounds)
        for r in range(rounds):
            winners = [w for (rr, w, res) in outcomes if rr == r and res == "saved"]
            self.assertEqual(len(winners), 1, f"round {r}: winners {winners}")
            # the winner's two contexts are both there: no mixed or partial write
            for ctx in _pair(r, winners[0]):
                got = store.get_latest(ctx.entity_id)
                self.assertEqual(got.values["worker"], winners[0], f"round {r}")
            if r % 2:  # the second entities of the losers were never written
                for w in range(workers):
                    if w != winners[0]:
                        self.assertIsNone(store.get_latest(f"pair-{r}-b-{w}"))

    # -- with the engine ---------------------------------------------------

    def test_ctx_engine_decisions_match_the_in_memory_store(self) -> None:
        # Same rules, same signals: every decision (trace_id included, it is
        # deterministic) and every saved context are identical. A persistent
        # store is closed and reopened halfway, with a new engine.
        store = self.make_context_store()
        reference = InMemoryContextStore()
        tested, expected = cascade_engine(store), cascade_engine(reference)
        for i, signal in enumerate(cascade_signals()):
            if i == 2 and "persistent" in self.capabilities:
                store = self.reopen_context_store(store)
                tested = cascade_engine(store)
            got, want = tested.evaluate(signal), expected.evaluate(signal)
            assert_typed_equal(self, dataclasses.asdict(got), dataclasses.asdict(want))
        self.assertEqual(max(len(d.trace.hops) for d in [got, want]), 3)
        for entity in CASCADE_ENTITIES:
            with self.subTest(entity):
                assert_typed_equal(self, store.get_latest(entity), reference.get_latest(entity))

    # -- namespaces, persistence -------------------------------------------

    def test_ctx_namespaces_are_isolated(self) -> None:
        self._require("namespace")
        a = self.make_context_store(namespace="tenant-a")
        b = self.make_context_store(namespace="tenant-b")
        default = self.make_context_store()
        a.save(_ctx("e1", 5, {"t": "a"}))
        self.assertIsNone(b.get_latest("e1"))
        self.assertIsNone(default.get_latest("e1"))
        b.save(_ctx("e1", 1, {"t": "b"}))  # same entity, own version line
        self.assertEqual(dict(a.get_latest("e1").values), {"t": "a"})
        self.assertEqual(dict(b.get_latest("e1").values), {"t": "b"})
        with self.assertRaises(StaleContextError) as caught:
            a.save(_ctx("e1", 5))
        self.assertEqual(caught.exception.entity_id, "e1")

    def test_ctx_survives_reopening(self) -> None:
        self._require("persistent")
        store = self.make_context_store()
        saved = FrozenContext(entity_id="e1", version=3, values=rich_values(),
                              causality=(uuid4(),), timestamp=Decimal("9"))
        store.save(saved)
        store = self.reopen_context_store(store)
        assert_typed_equal(self, store.get_latest("e1"), saved)
        with self.assertRaises(StaleContextError):
            store.save(_ctx("e1", 3))

    # -- concurrency ---------------------------------------------------------

    def test_ctx_threads_racing_on_one_version_one_wins(self) -> None:
        store = self.make_context_store()
        workers, rounds = 8, 20
        barrier = threading.Barrier(workers)
        outcomes: list[tuple[int, int, str]] = []
        lock = threading.Lock()

        def work(worker: int) -> None:
            for r in range(rounds):
                barrier.wait(timeout=60)
                try:
                    store.save(_ctx(f"race-{r}", 1, {"worker": worker}))
                    result = "saved"
                except StaleContextError:
                    result = "stale"
                with lock:
                    outcomes.append((r, worker, result))

        threads = [threading.Thread(target=work, args=(w,)) for w in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=120)
        self._check_race(store, outcomes, workers, rounds)

    def test_ctx_processes_racing_on_one_version_one_wins(self) -> None:
        self._require("multiprocess")
        factory, args, kwargs = self.process_factory()
        mp = multiprocessing.get_context("spawn")
        workers, rounds = 4, 20
        barrier = mp.Barrier(workers)
        results = mp.Queue()
        procs = [
            mp.Process(target=_process_save_race,
                       args=(factory, args, kwargs, barrier, rounds, results, w))
            for w in range(workers)
        ]
        for p in procs:
            p.start()
        outcomes = [results.get(timeout=120) for _ in range(workers * rounds)]
        for p in procs:
            p.join(timeout=60)
            self.assertEqual(p.exitcode, 0)
        store = self.make_context_store()
        self._check_race(store, outcomes, workers, rounds)

    def _check_race(self, store: ContextStore, outcomes: list, workers: int,
                    rounds: int) -> None:
        errors = [o for o in outcomes if o[2] not in ("saved", "stale")]
        self.assertEqual(errors, [])
        self.assertEqual(len(outcomes), workers * rounds)
        for r in range(rounds):
            winners = [w for (rr, w, res) in outcomes if rr == r and res == "saved"]
            self.assertEqual(len(winners), 1, f"round {r}: winners {winners}")
            self.assertEqual(store.get_latest(f"race-{r}").values["worker"], winners[0])

    # -- backend errors ------------------------------------------------------

    def test_ctx_backend_failure_raises_backend_error_with_cause(self) -> None:
        self._require("backend_errors")
        store = self.make_broken_context_store()
        for call in (lambda: store.get_latest("e1"), lambda: store.save(_ctx("e1", 1)),
                     lambda: store.save_all([_ctx("e1", 1), _ctx("e2", 1)])):
            with self.assertRaises(BackendError) as caught:
                call()
            self.assertIsNotNone(caught.exception.__cause__)


# ---------------------------------------------------------------------------
# FactStore
# ---------------------------------------------------------------------------


def _process_append(factory: Callable[..., Any], args: tuple, kwargs: dict,
                    barrier: Any, worker: int, count: int, shared_id: str,
                    results: Any) -> None:
    store = factory(*args, **kwargs)
    try:
        barrier.wait(timeout=60)
        for i in range(count):
            store.append(_fact("e1", str(i), {"worker": worker, "i": i}))
            store.append(_fact("shared", "1", {"worker": worker},
                               fact_id=UUID(shared_id)))
        results.put((worker, "done"))
    except Exception as exc:
        results.put((worker, f"error: {type(exc).__name__}: {exc}"))
    finally:
        close = getattr(store, "close", None)
        if close:
            close()


class FactStoreConformance(_Base):
    """Mixin for ``unittest.TestCase``: the ``FactStore`` contract, with the
    semantics of ``InMemoryFactStore``."""

    default_max_facts = 100_000

    def make_fact_store(self, **options: Any) -> FactStore:
        raise NotImplementedError

    def reopen_fact_store(self, store: FactStore) -> FactStore:
        raise NotImplementedError

    def make_broken_fact_store(self) -> FactStore:
        raise NotImplementedError

    def test_fact_unknown_returns_none_and_empty(self) -> None:
        store = self.make_fact_store()
        self.assertIsNone(store.get(uuid4()))
        self.assertEqual(store.query("nobody"), ())

    def test_fact_append_get_query(self) -> None:
        store = self.make_fact_store()
        fact = Fact(fact_id=uuid4(), entity_id="e1", fact_type="observed",
                    _payload={"n": 1, "items": [1, 2]}, timestamp=Decimal("3.0"),
                    causality=(uuid4(),))
        store.append(fact)
        self.assertEqual(store.get(fact.fact_id), fact)
        assert_typed_equal(self, store.get(fact.fact_id), fact)
        self.assertEqual(store.query("e1"), (fact,))

    def test_fact_query_keeps_insertion_order_and_filters_entity(self) -> None:
        store = self.make_fact_store()
        # timestamps deliberately out of order: the order is insertion order
        facts = [_fact("e1", "5"), _fact("e2", "1"), _fact("e1", "2"), _fact("e1", "9")]
        for f in facts:
            store.append(f)
        self.assertEqual(store.query("e1"), (facts[0], facts[2], facts[3]))
        self.assertEqual(store.query("e2"), (facts[1],))

    def test_fact_reappend_updates_without_duplicate_or_move(self) -> None:
        store = self.make_fact_store()
        first, second = _fact("e1", "1", {"v": 1}), _fact("e1", "2")
        store.append(first)
        store.append(second)
        updated = _fact("e1", "1", {"v": 2}, fact_id=first.fact_id)
        store.append(updated)
        self.assertEqual(store.query("e1"), (updated, second))
        self.assertEqual(dict(store.get(first.fact_id).payload), {"v": 2})

    def test_fact_query_bounds_are_inclusive(self) -> None:
        store = self.make_fact_store()
        facts = {ts: _fact("e1", ts) for ts in ("1", "2", "2.5", "3", "4")}
        for f in facts.values():
            store.append(f)

        def ts_of(result: tuple) -> list[str]:
            return [str(f.timestamp) for f in result]

        self.assertEqual(ts_of(store.query("e1", since=Decimal("2"), until=Decimal("3"))),
                         ["2", "2.5", "3"])
        self.assertEqual(ts_of(store.query("e1", since=Decimal("3"))), ["3", "4"])
        self.assertEqual(ts_of(store.query("e1", until=Decimal("2"))), ["1", "2"])
        self.assertEqual(ts_of(store.query("e1", since=Decimal("2.50"),
                                           until=Decimal("2.5"))), ["2.5"])
        self.assertEqual(store.query("e1", since=Decimal("5")), ())
        # bounds closer than float precision: the exact Decimal comparison wins
        near = _fact("e1", "1.00000000000000000001")
        store.append(near)
        self.assertEqual(store.query("e1", since=Decimal("1.00000000000000000001"),
                                     until=Decimal("1.00000000000000000001")), (near,))
        self.assertNotIn(near, store.query("e1", until=Decimal("1")))

    def test_fact_type_fidelity(self) -> None:
        store = self.make_fact_store()
        fact = Fact(fact_id=uuid4(), entity_id="e1", fact_type="observed",
                    _payload=rich_values(), timestamp=Decimal("1.10"),
                    causality=(_FIXED_UUID,))
        store.append(fact)
        assert_typed_equal(self, store.get(fact.fact_id), fact)
        assert_typed_equal(self, store.query("e1")[0], fact)

    def test_fact_odd_identifiers_are_kept_exactly(self) -> None:
        store = self.make_fact_store()
        facts = [Fact(uuid4(), name, name, {"i": i}, Decimal(i))
                 for i, name in enumerate(ODD_IDENTIFIERS)]
        for f in facts:
            store.append(f)
        for f in facts:
            with self.subTest(entity=f.entity_id):
                assert_typed_equal(self, store.get(f.fact_id), f)
                self.assertEqual(store.query(f.entity_id), (f,))
        self.assertEqual(store.query("\U0001f600"), ())  # not "\ud83d\ude00"

    def test_fact_query_bounds_are_checked(self) -> None:
        store = self.make_fact_store()
        fact = _fact("e1", "5")
        store.append(fact)
        self.assertEqual(store.query("e1", since=5, until=5), (fact,))  # int bounds
        for bad in (1.5, "5", True, Decimal("NaN")):
            with self.subTest(bad=bad):
                with self.assertRaises((TypeError, ValueError)):
                    store.query("e1", since=bad)
                with self.assertRaises((TypeError, ValueError)):
                    store.query("e1", until=bad)
        for bad in (Decimal("Infinity"), Decimal("-Infinity"), Decimal("sNaN")):
            with self.assertRaises(ValueError):
                store.query("e1", since=bad)

    def test_fact_engine_appends_the_same_facts_as_the_in_memory_store(self) -> None:
        store = self.make_fact_store()
        reference = InMemoryFactStore()
        tested, expected = cascade_engine(fact_store=store), cascade_engine(fact_store=reference)
        for signal in cascade_signals():
            got, want = tested.evaluate(signal), expected.evaluate(signal)
            assert_typed_equal(self, dataclasses.asdict(got), dataclasses.asdict(want))
        for entity in CASCADE_ENTITIES:
            with self.subTest(entity):
                got_facts, want_facts = store.query(entity), reference.query(entity)
                self.assertEqual(len(got_facts), len(want_facts))
                for g, w in zip(got_facts, want_facts):
                    assert_typed_equal(self, g, w)

    def test_fact_max_facts_evicts_oldest(self) -> None:
        store = self.make_fact_store(max_facts=3)
        facts = [_fact("e1", str(i)) for i in range(5)]
        for f in facts[:3]:
            store.append(f)
        store.append(facts[0])  # known id: no eviction
        self.assertEqual(len(store.query("e1")), 3)
        store.append(facts[3])
        store.append(facts[4])
        self.assertEqual(store.query("e1"), tuple(facts[2:]))
        self.assertIsNone(store.get(facts[0].fact_id))

    def test_fact_max_facts_counts_across_entities(self) -> None:
        store = self.make_fact_store(max_facts=2)
        a, b, c = _fact("e1", "1"), _fact("e2", "1"), _fact("e3", "1")
        for f in (a, b, c):
            store.append(f)
        self.assertEqual((store.query("e1"), store.query("e2"), store.query("e3")),
                         ((), (b,), (c,)))

    def test_fact_max_facts_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            self.make_fact_store(max_facts=0)

    def test_fact_max_age(self) -> None:
        self._require("max_age")
        clock = ManualClock(Decimal(100))
        store = self.make_fact_store(max_age=Decimal(10), clock=clock)
        old, edge, fresh = _fact("e1", "89"), _fact("e1", "90"), _fact("e1", "95")
        for f in (old, edge, fresh):
            store.append(f)
        # older than now - max_age (90): never returned, the edge is kept
        self.assertEqual(store.query("e1"), (edge, fresh))
        self.assertIsNone(store.get(old.fact_id))
        clock.set(Decimal(103))
        self.assertEqual(store.query("e1"), (fresh,))
        # deleted at the next append: still absent when read with an earlier
        # clock, under which it would otherwise be visible again
        store.append(_fact("e2", "103"))
        clock.set(Decimal(100))
        self.assertIsNone(store.get(edge.fact_id))
        self.assertEqual(store.query("e1"), (fresh,))

    def test_fact_max_age_is_exact_whatever_the_decimal_context(self) -> None:
        # now - max_age needs 19 digits here: a thread context with a small
        # precision would round the cutoff and hide or keep the wrong facts.
        self._require("max_age")
        clock = ManualClock(Decimal("1767225600.000000001"))
        store = self.make_fact_store(max_age=Decimal("0.000000001"), clock=clock)
        edge, old = _fact("e1", "1767225600.000000000"), _fact("e1", "1767225599.999999999")
        with decimal.localcontext() as ctx:
            ctx.prec = 6
            ctx.rounding = decimal.ROUND_UP
            store.append(old)
            store.append(edge)
            self.assertEqual(store.query("e1"), (edge,))
            self.assertIsNone(store.get(old.fact_id))
            self.assertEqual(store.get(edge.fact_id), edge)

    def test_fact_max_age_requires_a_clock(self) -> None:
        self._require("max_age")
        with self.assertRaises(ValueError):
            self.make_fact_store(max_age=Decimal(10))

    def test_fact_namespaces_are_isolated(self) -> None:
        self._require("namespace")
        a = self.make_fact_store(namespace="tenant-a", max_facts=2)
        b = self.make_fact_store(namespace="tenant-b", max_facts=2)
        shared = uuid4()
        fa = _fact("e1", "1", {"t": "a"}, fact_id=shared)
        fb = _fact("e1", "1", {"t": "b"}, fact_id=shared)
        a.append(fa)
        b.append(fb)
        self.assertEqual(a.get(shared), fa)
        self.assertEqual(b.get(shared), fb)
        for i in range(3):  # retention of b does not evict a
            b.append(_fact("e1", str(i + 2)))
        self.assertEqual(a.query("e1"), (fa,))
        self.assertIsNone(self.make_fact_store().get(shared))

    def test_fact_survives_reopening(self) -> None:
        self._require("persistent")
        store = self.make_fact_store()
        facts = [_fact("e1", str(i), rich_values() if i == 0 else None) for i in range(3)]
        for f in facts:
            store.append(f)
        store = self.reopen_fact_store(store)
        for got, f in zip(store.query("e1"), facts):
            assert_typed_equal(self, got, f)

    def test_fact_threads_append_and_query_consistently(self) -> None:
        self._require("thread_safe_facts")
        store = self.make_fact_store()
        workers, per_worker = 6, 40
        errors: list[str] = []
        stop = threading.Event()

        def writer(w: int) -> None:
            try:
                for i in range(per_worker):
                    store.append(_fact("e1", str(i), {"w": w, "i": i}))
            except Exception as exc:
                errors.append(repr(exc))

        def reader() -> None:
            try:
                while not stop.is_set():
                    seen = store.query("e1")
                    if len({f.fact_id for f in seen}) != len(seen):
                        errors.append("duplicate in query")
            except Exception as exc:
                errors.append(repr(exc))

        readers = [threading.Thread(target=reader) for _ in range(2)]
        writers = [threading.Thread(target=writer, args=(w,)) for w in range(workers)]
        for t in readers + writers:
            t.start()
        for t in writers:
            t.join(timeout=120)
        stop.set()
        for t in readers:
            t.join(timeout=60)
        self.assertEqual(errors, [])
        self.assertEqual(len(store.query("e1")), workers * per_worker)

    def test_fact_processes_append_without_loss(self) -> None:
        self._require("multiprocess")
        factory, args, kwargs = self.process_factory()
        mp = multiprocessing.get_context("spawn")
        workers, count = 4, 25
        shared = str(uuid4())
        barrier = mp.Barrier(workers)
        results = mp.Queue()
        procs = [
            mp.Process(target=_process_append,
                       args=(factory, args, kwargs, barrier, w, count, shared, results))
            for w in range(workers)
        ]
        for p in procs:
            p.start()
        outcomes = [results.get(timeout=120) for _ in range(workers)]
        for p in procs:
            p.join(timeout=60)
        self.assertEqual(sorted(o[1] for o in outcomes), ["done"] * workers)
        store = self.make_fact_store()
        self.assertEqual(len(store.query("e1")), workers * count)
        self.assertEqual(len(store.query("shared")), 1)

    def test_fact_backend_failure_raises_backend_error_with_cause(self) -> None:
        self._require("backend_errors")
        store = self.make_broken_fact_store()
        for call in (lambda: store.append(_fact()), lambda: store.get(uuid4()),
                     lambda: store.query("e1")):
            with self.assertRaises(BackendError) as caught:
                call()
            self.assertIsNotNone(caught.exception.__cause__)

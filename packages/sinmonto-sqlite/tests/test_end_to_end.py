"""A DecisionEngine with the SQLite stores, end to end."""

from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid5

import _support  # noqa: F401
from sinmonto import (
    DecisionEngine,
    Effect,
    Fact,
    Field,
    InMemoryContextStore,
    InMemoryFactStore,
    ManualClock,
    Signal,
    rule,
)
from sinmonto_conformance import assert_typed_equal

from sinmonto_sqlite import SQLiteContextStore, SQLiteFactStore

_RUN = textwrap.dedent(
    """
    import sys
    from decimal import Decimal
    from uuid import UUID
    from sinmonto import DecisionEngine, Fact, ManualClock, Signal, rule
    from sinmonto_sqlite import SQLiteContextStore, SQLiteFactStore

    path, step = sys.argv[1], int(sys.argv[2])
    clock = ManualClock(Decimal(step))
    engine = DecisionEngine(clock=clock, fact_store=SQLiteFactStore(path),
                            context_store=SQLiteContextStore(path))

    @rule(name="count", engine=engine)
    def count(ctx, fact):
        seen = ctx.get("seen", set())
        seen.add(fact.payload["item"])
        return {"visits": ctx.get("visits", 0) + 1, "seen": seen,
                "last": (step, Decimal("0.10") * step)}

    engine.compile()
    fact = Fact(UUID(int=step), "device-7", "reading", {"item": f"i{step}"},
                Decimal(step))
    decision = engine.evaluate(Signal(UUID(int=1000 + step), fact, "reading",
                                      Decimal(step)))
    print(decision.context_version)
    """
)


class RestartTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="sinmonto-sqlite-")
        self.path = os.path.join(self.dir, "state.db")

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def _run(self, step: int) -> str:
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
        done = subprocess.run([sys.executable, "-c", _RUN, self.path, str(step)],
                              capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_state_survives_process_restarts(self) -> None:
        self.assertEqual([self._run(step) for step in (1, 2, 3)], ["1", "2", "3"])
        with SQLiteContextStore(self.path) as contexts, SQLiteFactStore(self.path) as facts:
            ctx = contexts.get_latest("device-7")
            self.assertEqual(ctx.version, 3)
            assert_typed_equal(self, dict(ctx.values), {
                "visits": 3, "seen": {"i1", "i2", "i3"}, "last": (3, Decimal("0.30")),
            })
            self.assertEqual([f.payload["item"] for f in facts.query("device-7")],
                             ["i1", "i2", "i3"])
            self.assertEqual(ctx.causality, (UUID(int=3),))


def _build_engine(fact_store: Any, context_store: Any) -> DecisionEngine:
    """A three-entity cascade: an order reserves stock, stock alerts ops."""
    engine = DecisionEngine(clock=ManualClock(Decimal(5)), fact_store=fact_store,
                            context_store=context_store)

    @rule(name="order_placed", priority=10, condition=Field("qty") > 0, engine=engine)
    def order_placed(ctx: Any, fact: Fact) -> Any:
        if fact.fact_type != "order":
            return None
        derived = Fact(uuid5(fact.fact_id, "reserve"), "warehouse", "reserve",
                       {"qty": fact.payload["qty"], "sku": fact.payload["sku"]},
                       fact.timestamp, (fact.fact_id,))
        return [
            {"orders": ctx.get("orders", 0) + 1},
            Signal(uuid5(fact.fact_id, "reserve-signal"), derived, "reserve",
                   fact.timestamp),
        ]

    @rule(name="reserve_stock", priority=5, condition=Field("sku") != "", engine=engine)
    def reserve_stock(ctx: Any, fact: Fact) -> Any:
        if fact.fact_type != "reserve":
            return None
        stock = dict(ctx.get("stock", {"A": 3, "B": 1}))
        stock[fact.payload["sku"]] -= fact.payload["qty"]
        out: list[Any] = [{"stock": stock}]
        if stock[fact.payload["sku"]] < 1:
            alert = Fact(uuid5(fact.fact_id, "alert"), "ops", "low_stock",
                         {"sku": fact.payload["sku"], "left": stock[fact.payload["sku"]]},
                         fact.timestamp, (fact.fact_id,))
            out.append(Signal(uuid5(fact.fact_id, "alert-signal"), alert, "low_stock",
                              fact.timestamp))
        return out

    @rule(name="alert_ops", condition=Field("left") < 1, engine=engine)
    def alert_ops(ctx: Any, fact: Fact) -> Any:
        alerts = list(ctx.get("alerts", []))
        alerts.append(fact.payload["sku"])
        return [Effect("NOTIFY", {"sku": fact.payload["sku"]}, "alert_ops"),
                {"alerts": alerts, "skus": set(alerts)}]

    engine.compile()
    return engine


def _signals() -> list[Signal]:
    out = []
    for i, (sku, qty) in enumerate([("A", 1), ("B", 1), ("A", 2), ("A", 0)]):
        fact = Fact(UUID(int=i + 1), "customer-1", "order", {"sku": sku, "qty": qty},
                    Decimal(5))
        out.append(Signal(UUID(int=100 + i), fact, "order", Decimal(5)))
    return out


def _comparable(decision: Any) -> dict:
    data = dataclasses.asdict(decision)
    data["trace"].pop("trace_id")  # random per evaluation, by contract
    return data


class CascadeEquivalenceTest(unittest.TestCase):
    def test_multi_entity_cascade_matches_in_memory_stores(self) -> None:
        tmp = tempfile.mkdtemp(prefix="sinmonto-sqlite-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "state.db")
        mem_ctx, mem_facts = InMemoryContextStore(), InMemoryFactStore()
        sql_ctx, sql_facts = SQLiteContextStore(path), SQLiteFactStore(path)
        self.addCleanup(sql_ctx.close)
        self.addCleanup(sql_facts.close)
        mem_engine = _build_engine(mem_facts, mem_ctx)
        sql_engine = _build_engine(sql_facts, sql_ctx)

        hops = 0
        for signal in _signals():
            expected = mem_engine.evaluate(signal)
            got = sql_engine.evaluate(signal)
            self.assertEqual(_comparable(got), _comparable(expected))
            hops = max(hops, max((t.hop for t in got.trace.rule_traces), default=0))
        self.assertEqual(hops, 2)  # the cascade did reach a third entity

        for entity in ("customer-1", "warehouse", "ops"):
            with self.subTest(entity):
                assert_typed_equal(self, sql_ctx.get_latest(entity),
                                   mem_ctx.get_latest(entity))
                self.assertEqual(sql_facts.query(entity), mem_facts.query(entity))
        self.assertEqual(sql_ctx.get_latest("ops").values["skus"], {"A", "B"})


if __name__ == "__main__":
    unittest.main()

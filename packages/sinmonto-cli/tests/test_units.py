"""Unit tests: events, output encoding, policy loading."""

from __future__ import annotations

import contextlib
import io
import shutil
import sys
import tempfile
import textwrap
import unittest
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import _support  # noqa: F401
from sinmonto import InMemoryContextStore

from sinmonto_cli._cli import EXIT_USAGE, main
from sinmonto_cli._clock import CliClock
from sinmonto_cli._events import InputError, build_signal, parse_json
from sinmonto_cli._output import display, json_value
from sinmonto_cli._policy import PolicyError, build_engine, load_policy


class EventTest(unittest.TestCase):
    def signal(self, event: object, **kwargs: object):
        options = {"now": Decimal(7), "index": 1, "deterministic": False}
        options.update(kwargs)
        return build_signal(event, **options)

    def test_full_event(self) -> None:
        s = self.signal({
            "entity_id": "e", "fact": {"type": "t", "payload": {"a": [1, {"b": None}]},
                                        "id": "00000000-0000-0000-0000-000000000001",
                                        "timestamp": "12.50",
                                        "causality": ["00000000-0000-0000-0000-000000000003"]},
            "signal": {"type": "s", "id": "00000000-0000-0000-0000-000000000002",
                       "timestamp": 13},
        })
        self.assertEqual((s.entity_id, s.signal_type, s.timestamp), ("e", "s", Decimal(13)))
        self.assertEqual(s.signal_id, UUID(int=2))
        self.assertEqual((s.fact.fact_id, s.fact.fact_type, str(s.fact.timestamp)),
                         (UUID(int=1), "t", "12.50"))
        self.assertEqual(s.fact.causality, (UUID(int=3),))
        self.assertEqual(s.fact.payload, {"a": [1, {"b": None}]})

    def test_defaults(self) -> None:
        s = self.signal({"entity_id": "e", "fact": {"type": "reading", "payload": {}}})
        self.assertEqual((s.signal_type, s.timestamp, s.fact.timestamp),
                         ("reading", Decimal(7), Decimal(7)))
        timer = self.signal({"entity_id": "e"})
        self.assertEqual((timer.fact, timer.signal_type, timer.entity_id), (None, "timer", "e"))

    def test_timestamps(self) -> None:
        for value, expected in (("1.10", "1.10"), (3, "3"), (2.5, "2.5"), (0.1, "0.1")):
            s = self.signal({"entity_id": "e", "signal": {"timestamp": value}})
            self.assertEqual(str(s.timestamp), expected)
        for value in (True, None, "abc", "Infinity", [1]):
            with self.subTest(value=value):
                with self.assertRaises(InputError):
                    self.signal({"entity_id": "e", "signal": {"timestamp": value}})

    def test_deterministic_identifiers(self) -> None:
        event = {"entity_id": "e", "fact": {"type": "t", "payload": {"x": 1}}}
        a = self.signal(event, deterministic=True)
        b = self.signal(event, deterministic=True)
        c = self.signal(event, deterministic=True, index=2)
        self.assertEqual((a.signal_id, a.fact.fact_id), (b.signal_id, b.fact.fact_id))
        self.assertNotEqual(a.signal_id, c.signal_id)
        self.assertNotEqual(a.signal_id, a.fact.fact_id)
        self.assertEqual(a.signal_id.version, 5)
        r1, r2 = self.signal(event), self.signal(event)
        self.assertNotEqual(r1.signal_id, r2.signal_id)

    def test_errors_name_the_field(self) -> None:
        cases = [
            ([], "event: expected a JSON object"),
            ({"entity_id": 3}, "event.entity_id"),
            ({"entity_id": "e", "fact": {"payload": {}}}, "event.fact: missing field type"),
            ({"entity_id": "e", "fact": {"type": "t", "payload": {}, "causality": "x"}},
             "event.fact.causality"),
            ({"entity_id": "e", "fact": {"type": "t", "payload": {}, "causality": ["x"]}},
             "event.fact.causality[0]"),
            ({"entity_id": "e", "signal": {"kind": "x"}}, "event.signal: unknown field(s) kind"),
            ({"entity_id": "e", "signal": {"type": ""}}, "event.signal.type"),
        ]
        for event, message in cases:
            with self.subTest(event=event):
                with self.assertRaises(InputError) as caught:
                    self.signal(event)
                self.assertIn(message, str(caught.exception))

    def test_numbers(self) -> None:
        self.assertIs(type(parse_json('{"a": 1.5}', decimal=False)["a"]), float)
        self.assertEqual(parse_json('{"a": 1.50}', decimal=True)["a"], Decimal("1.50"))
        self.assertIs(type(parse_json('{"a": 2}', decimal=True)["a"]), int)
        for text in ('{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}'):
            with self.assertRaises(InputError):
                parse_json(text, decimal=False)


class OutputTest(unittest.TestCase):
    def test_json_value(self) -> None:
        self.assertEqual(json_value({
            "d": Decimal("1.20"), "u": UUID(int=1), "b": b"\x00\xff", "t": (1, 2),
            "s": {"b", "a", 3}, "f": frozenset(), "n": float("nan"), "i": float("-inf"),
            1: "int key", "o": object.__new__(type("Opaque", (), {"__repr__": lambda s: "<o>"})),
        }), {
            "d": "1.20", "u": "00000000-0000-0000-0000-000000000001", "b": "AP8=",
            "t": [1, 2], "s": ["a", "b", 3], "f": [], "n": "NaN", "i": "-Infinity",
            "1": "int key", "o": "<o>",
        })

    def test_display_is_deterministic(self) -> None:
        self.assertEqual(display({"z": {"b", "a"}, "t": (1,), "e": set()}),
                         "{'z': {'a', 'b'}, 't': (1,), 'e': set()}")


class PolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="sinmonto-cli-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def write(self, source: str, name: str = "policy.py") -> Path:
        path = self.dir / name
        path.write_text(textwrap.dedent(source), encoding="utf-8")
        return path

    def test_recording_engine_sees_decorator_and_add_rule(self) -> None:
        path = self.write("""
            from sinmonto import Rule, rule
            def register(engine, settings):
                assert settings == {"k": 1}
                settings["k"] = 2  # a private copy
                @rule(name="a", priority=2, engine=engine)
                def a(ctx, fact):
                    return None
                engine.add_rule(Rule("b", 5, None, lambda ctx, fact: None))
        """)
        settings = {"k": 1}
        engine = build_engine(path, settings, clock=CliClock(), context_store=InMemoryContextStore())
        self.assertEqual([(r.rule_id, r.priority) for r in engine.registered_rules],
                         [("a", 2), ("b", 5)])
        self.assertEqual(settings, {"k": 1})

    def test_policy_prints_go_to_stderr(self) -> None:
        path = self.write("print('import')\ndef register(engine, settings):\n    print('reg')\n")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            build_engine(path, {}, clock=CliClock(), context_store=InMemoryContextStore())
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue().split(), ["import", "reg"])

    def test_same_behaviour_as_the_sinmonto_mcp_loader(self) -> None:
        try:
            from sinmonto_mcp._guard import StartupError
            from sinmonto_mcp._guard import load_policy as mcp_load_policy
        except ImportError:
            self.skipTest("sinmonto-mcp is not installed")
        cases = {
            "missing": self.dir / "missing.py",
            "syntax": self.write("def register(:\n", "syntax.py"),
            "raises": self.write("raise ImportError('x')\n", "raises.py"),
            "no register": self.write("x = 1\n", "noreg.py"),
            "not callable": self.write("register = 3\n", "notcallable.py"),
            "ok": self.write("def register(engine, settings):\n    pass\n", "ok.py"),
        }
        for label, path in cases.items():
            with self.subTest(label):
                outcomes = []
                for loader, error in ((load_policy, PolicyError), (mcp_load_policy, StartupError)):
                    try:
                        loader(path)
                        outcomes.append("ok")
                    except error as exc:
                        outcomes.append(str(exc))
                self.assertEqual(outcomes[0], outcomes[1])


class StateOptionTest(unittest.TestCase):
    def test_state_without_sinmonto_sqlite_is_a_usage_error(self) -> None:
        saved = sys.modules.get("sinmonto_sqlite")
        sys.modules["sinmonto_sqlite"] = None  # type: ignore[assignment]  # import fails
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = main(["eval", str(_support.EXAMPLES / "policies" / "iot_overheat.py"),
                             str(_support.EXAMPLES / "events" / "reading.json"),
                             "--state", "x.db"])
        finally:
            if saved is None:
                del sys.modules["sinmonto_sqlite"]
            else:
                sys.modules["sinmonto_sqlite"] = saved
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("pip install 'sinmonto-cli[sqlite]'", err.getvalue())


class ClockTest(unittest.TestCase):
    def test_fixed_and_floor(self) -> None:
        fixed = CliClock(Decimal(5))
        fixed.raise_floor(Decimal(100))
        self.assertEqual(fixed.now(), Decimal(5))
        wall = CliClock()
        future = wall.now() + 1000
        wall.raise_floor(future)
        self.assertEqual(wall.now(), future)
        self.assertGreaterEqual(wall.now(), future)


if __name__ == "__main__":
    unittest.main()

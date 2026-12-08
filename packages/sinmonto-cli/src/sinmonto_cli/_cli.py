"""The ``sinmonto`` command: ``check`` and ``eval``."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import IO, Any, Iterator, Sequence

from sinmonto import ContextStore, EngineError, InMemoryContextStore

from ._clock import CliClock
from ._events import InputError, build_signal, parse_json
from ._output import (
    CHECK_SCHEMA,
    check_text,
    decision_record,
    decision_text,
    dumps,
    error_record,
)
from ._policy import PolicyError, RecordingEngine, build_engine

# Stable exit codes.
EXIT_OK = 0
EXIT_FAIL_ON = 1
EXIT_USAGE = 2
EXIT_INPUT = 3
EXIT_POLICY = 4
EXIT_RULE_ERRORS = 5
EXIT_RUNTIME = 6

# When several outcomes happen in one run, the most severe wins.
_SEVERITY = [EXIT_OK, EXIT_FAIL_ON, EXIT_RULE_ERRORS, EXIT_INPUT, EXIT_RUNTIME]

_EPILOG = """\
exit codes:
  0  success
  1  --fail-on: a decision produced an effect of a listed type
  2  usage error (invalid option, missing sinmonto-sqlite for --state)
  3  invalid input (unreadable file, invalid JSON, invalid event)
  4  invalid policy or settings
  5  rule errors (a decision has has_errors)
  6  runtime error (clock, state store, stale context)
in a batch, the most severe outcome wins: 6 > 3 > 5 > 1 > 0.

state: without --state, contexts live in memory and are lost when the command
ends (they are shared by the lines of one --batch run).
"""


class _Usage(Exception):
    pass


def _worst(a: int, b: int) -> int:
    return a if _SEVERITY.index(a) >= _SEVERITY.index(b) else b


def _decimal_arg(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not value.is_finite():
        raise argparse.ArgumentTypeError("must be a finite number")
    return value


def _parser() -> argparse.ArgumentParser:
    from . import __version__

    parser = argparse.ArgumentParser(
        prog="sinmonto",
        description="Evaluate sinmonto rules from the command line: a Python policy "
                    "file decides, events and decisions are JSON.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"sinmonto-cli {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("policy", metavar="POLICY", type=Path,
                       help="Python policy file that defines register(engine, settings)")
        p.add_argument("--settings", metavar="FILE", type=Path,
                       help="JSON object passed to register() as settings (default: {})")

    check = sub.add_parser("check", help="load and compile a policy, list its rules",
                           epilog=_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    common(check)
    check.add_argument("--format", choices=("text", "json"), default="text",
                       help="output format (default: text)")

    ev = sub.add_parser("eval", help="evaluate events and write decisions",
                        epilog=_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    common(ev)
    ev.add_argument("input", metavar="INPUT", nargs="?", default="-",
                    help="event file; '-' or absent: standard input")
    ev.add_argument("--batch", action="store_true",
                    help="one JSON event per line in, one JSON decision per line out")
    ev.add_argument("--format", choices=("json", "text"), default="json",
                    help="output format (default: json)")
    ev.add_argument("--now", metavar="DECIMAL", type=_decimal_arg,
                    help="evaluate at this fixed instant (Unix seconds); missing "
                         "identifiers are then derived from the input, for "
                         "reproducible output")
    ev.add_argument("--state", metavar="FILE", type=Path,
                    help="keep entity contexts in this SQLite file between runs "
                         "(needs: pip install 'sinmonto-cli[sqlite]')")
    ev.add_argument("--namespace", metavar="NAME", default="",
                    help="sinmonto-sqlite namespace, with --state (default: '')")
    ev.add_argument("--fail-on", metavar="EFFECT_TYPE", action="append", default=[],
                    help="exit with code 1 if a decision produces an effect of this "
                         "type (repeatable)")
    ev.add_argument("--decimal", action="store_true",
                    help="read non-integer numbers of the events as Decimal, not float")
    ev.add_argument("--omit-trace-id", action="store_true",
                    help="leave out trace_id (random by contract) from the JSON output")
    return parser


def _settings(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PolicyError(f"cannot read settings {path}: {exc}") from None
    if type(data) is not dict:
        raise PolicyError(f"settings {path}: expected a JSON object")
    return data


def _context_store(args: argparse.Namespace) -> ContextStore:
    if getattr(args, "state", None) is None:
        if getattr(args, "namespace", ""):
            raise _Usage("--namespace is only used with --state")
        return InMemoryContextStore()
    try:
        from sinmonto_sqlite import SQLiteContextStore
    except ImportError:
        raise _Usage("--state needs sinmonto-sqlite: pip install 'sinmonto-cli[sqlite]'") \
            from None
    return SQLiteContextStore(args.state, namespace=args.namespace)


def _check(args: argparse.Namespace, out: IO[str]) -> int:
    engine = build_engine(args.policy, _settings(args.settings), clock=CliClock(),
                          context_store=InMemoryContextStore())
    rules = [(r.rule_id, r.priority) for r in engine.registered_rules]
    if args.format == "json":
        out.write(dumps({"schema": CHECK_SCHEMA, "policy": str(args.policy),
                         "rules": [{"rule_id": r, "priority": p} for r, p in rules]},
                        pretty=True) + "\n")
    else:
        out.write(check_text(str(args.policy), rules) + "\n")
    return EXIT_OK


def _events(args: argparse.Namespace) -> Iterator[tuple[int, str]]:
    """(number, text) of each event. Raises InputError if the input is unreadable."""
    try:
        stream = sys.stdin if args.input == "-" else open(args.input, encoding="utf-8")
    except OSError as exc:
        raise InputError(f"cannot read {args.input}: {exc}") from None
    try:
        if not args.batch:
            yield 1, stream.read()
            return
        number = 0
        for line in iter(stream.readline, ""):
            number += 1
            if line.strip():
                yield number, line
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"cannot read {args.input}: {exc}") from None
    finally:
        if stream is not sys.stdin:
            stream.close()


def _eval(args: argparse.Namespace, out: IO[str]) -> int:
    clock = CliClock(args.now)
    store = _context_store(args)
    engine: RecordingEngine = build_engine(args.policy, _settings(args.settings),
                                           clock=clock, context_store=store)
    priorities = {r.rule_id: r.priority for r in engine.registered_rules}
    fail_on = set(args.fail_on)
    code = EXIT_OK

    def emit(text: str) -> None:
        out.write(text + "\n")
        out.flush()

    def problem(number: int, kind: str, exit_code: int, message: str) -> int:
        if args.batch:
            if args.format == "json":
                emit(dumps(error_record(number, kind, message), pretty=False))
            else:
                emit(f"line {number}: {kind.replace('_', ' ')}: {message}\n")
        else:
            sys.stderr.write(f"sinmonto: {kind.replace('_', ' ')}: {message}\n")
        return exit_code

    for number, text in _events(args):
        try:
            data = parse_json(text, decimal=args.decimal)
            signal = build_signal(data, now=clock.now(), index=number,
                                  deterministic=args.now is not None)
        except InputError as exc:
            code = _worst(code, problem(number, "invalid_input", EXIT_INPUT, str(exc)))
            continue
        try:
            if args.state is not None:
                previous = store.get_latest(signal.entity_id)
                if previous is not None:
                    clock.raise_floor(previous.timestamp)
            # Rules run user code: what they print goes to stderr, not into the output.
            with contextlib.redirect_stdout(sys.stderr):
                decision = engine.evaluate(signal)
            context = store.get_latest(decision.entity_id)
        except EngineError as exc:
            code = _worst(code, problem(number, "runtime_error", EXIT_RUNTIME,
                                        f"{type(exc).__name__}: {exc}"))
            continue
        if args.format == "json":
            record = decision_record(decision, priorities=priorities, context=context,
                                     omit_trace_id=args.omit_trace_id)
            emit(dumps(record, pretty=not args.batch))
        else:
            emit(decision_text(decision, priorities=priorities) + ("\n" if args.batch else ""))
        if decision.has_errors:
            code = _worst(code, EXIT_RULE_ERRORS)
        if fail_on and any(e.effect_type in fail_on for e in decision.effects):
            code = _worst(code, EXIT_FAIL_ON)
    return code


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    out = sys.stdout
    try:
        if args.command == "check":
            return _check(args, out)
        return _eval(args, out)
    except _Usage as exc:
        sys.stderr.write(f"sinmonto: {exc}\n")
        return EXIT_USAGE
    except PolicyError as exc:
        sys.stderr.write(f"sinmonto: invalid policy: {exc}\n")
        return EXIT_POLICY
    except InputError as exc:
        sys.stderr.write(f"sinmonto: invalid input: {exc}\n")
        return EXIT_INPUT
    except EngineError as exc:  # e.g. the state file cannot be opened
        sys.stderr.write(f"sinmonto: runtime error: {type(exc).__name__}: {exc}\n")
        return EXIT_RUNTIME

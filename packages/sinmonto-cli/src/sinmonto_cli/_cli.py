"""The ``sinmonto`` command: ``check`` and ``eval``."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import IO, Any, Iterator, Sequence

from sinmonto import (
    ContextStore,
    EngineError,
    FactSchemaError,
    InMemoryContextStore,
    MaxDerivedDepthExceededError,
    RuleEvaluationError,
)

from ._clock import CliClock
from ._events import PAYLOAD_FORMATS, InputError, _numbers_to_floats, build_signal, parse_json
from ._output import (
    check_record,
    check_text,
    decision_record,
    decision_text,
    dumps,
    error_record,
    safe,
)
from ._policy import PolicyError, build_engine
from ._store import RecordingContextStore

# Stable exit codes.
EXIT_OK = 0
EXIT_FAIL_ON = 1
EXIT_USAGE = 2
EXIT_INPUT = 3
EXIT_POLICY = 4
EXIT_RULE_ERRORS = 5
EXIT_RUNTIME = 6
EXIT_UNKNOWNS = 7

# When several outcomes happen in one run, the most severe wins.
_SEVERITY = [EXIT_OK, EXIT_FAIL_ON, EXIT_UNKNOWNS, EXIT_RULE_ERRORS, EXIT_INPUT, EXIT_RUNTIME]

#: Default of --max-event-bytes: 1 MiB per event.
DEFAULT_MAX_EVENT_BYTES = 1_048_576

_BOM = b"\xef\xbb\xbf"

_EPILOG = """\
exit codes:
  0  success
  1  --fail-on: a decision produced an effect of a listed type
  2  usage error (invalid option, missing sinmonto-sqlite for --state)
  3  invalid input (unreadable file, invalid JSON, invalid event, a fact
     that does not follow its schema)
  4  invalid policy or settings
  5  rule errors (a decision has has_errors, or a rule failed under
     rule_error_policy "fail_loud")
  6  runtime error (clock, state store, stale context, output closed)
  7  unknowns: a candidate rule could not decide (has_unknowns)
in a batch, the most severe outcome wins: 6 > 3 > 5 > 7 > 1 > 0.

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


def _size_arg(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _effect_type_arg(text: str) -> str:
    if not text:
        raise argparse.ArgumentTypeError("an effect type is a non-empty string")
    return text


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

    check = sub.add_parser("check", help="load and compile a policy, describe its rules",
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
                    type=_effect_type_arg,
                    help="exit with code 1 if a decision produces an effect of this "
                         "type (repeatable)")
    ev.add_argument("--payloads", choices=PAYLOAD_FORMATS, default="json",
                    help="how fact payloads are written: 'json', a JSON object "
                         "(default), or 'format1', the format-1 encoding of a "
                         "mapping (decimals, dates, UUIDs, bytes, sets...)")
    ev.add_argument("--decimal", action="store_true",
                    help="with JSON payloads, read non-integer numbers as Decimal "
                         "(exact), not float")
    ev.add_argument("--max-event-bytes", metavar="N", type=_size_arg,
                    default=DEFAULT_MAX_EVENT_BYTES,
                    help=f"largest event accepted, in bytes (default: "
                         f"{DEFAULT_MAX_EVENT_BYTES}); a larger one is invalid input")
    return parser


def _settings(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        text = path.read_bytes().removeprefix(_BOM).decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PolicyError(f"cannot read settings {path}: {exc}") from None
    try:
        holder = {"settings": parse_json(text)}
        _numbers_to_floats(holder, "settings", "settings",
                           "is too large for a float")
    except InputError as exc:
        raise PolicyError(f"settings {path}: {exc}") from None
    if type(holder["settings"]) is not dict:
        raise PolicyError(f"settings {path}: expected a JSON object")
    return holder["settings"]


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
    if args.format == "json":
        out.write(dumps(check_record(str(args.policy), engine), pretty=True) + "\n")
    else:
        out.write(check_text(str(args.policy), engine) + "\n")
    return EXIT_OK


def _decode(content: bytes) -> tuple[str | None, str | None]:
    try:
        return content.decode("utf-8"), None
    except UnicodeDecodeError as exc:
        return None, f"not valid UTF-8 ({exc.reason} at byte {exc.start})"


def _events(args: argparse.Namespace) -> Iterator[tuple[int, str | None, str | None]]:
    """(number, text, problem) of each event, read as UTF-8 bytes, at most
    ``--max-event-bytes`` each. Raises InputError if the input is unreadable."""
    limit = args.max_event_bytes
    stdin = args.input == "-"
    try:
        stream = sys.stdin.buffer if stdin else open(args.input, "rb")
    except OSError as exc:
        raise InputError(f"cannot read {args.input}: {exc}") from None
    try:
        if not args.batch:
            data = stream.read(limit + len(_BOM) + 1).removeprefix(_BOM)
            if len(data) > limit:
                yield 1, None, f"the event is larger than {limit} bytes (--max-event-bytes)"
            else:
                yield (1, *_decode(data))
            return
        number = 0
        while True:
            raw = stream.readline(limit + 2 + (len(_BOM) if number == 0 else 0))
            if not raw:
                return
            if number == 0:
                raw = raw.removeprefix(_BOM)
            number += 1
            content = raw[:-1] if raw.endswith(b"\n") else raw
            content = content.removesuffix(b"\r")
            if len(content) > limit:
                while not raw.endswith(b"\n"):  # skip the rest of the line
                    raw = stream.readline(65536)
                    if not raw:
                        break
                yield number, None, f"the line is longer than {limit} bytes (--max-event-bytes)"
                continue
            if content.strip():
                yield (number, *_decode(content))
    except OSError as exc:
        raise InputError(f"cannot read {args.input}: {exc}") from None
    finally:
        if not stdin:
            stream.close()


def _eval(args: argparse.Namespace, out: IO[str]) -> int:
    if args.decimal and args.payloads == "format1":
        raise _Usage("--decimal applies to JSON payloads; a format-1 payload writes its "
                     "decimals as such")
    clock = CliClock(args.now)
    store = RecordingContextStore(_context_store(args), clock)
    engine = build_engine(args.policy, _settings(args.settings),
                          clock=clock, context_store=store)
    rules = engine.rules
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
                emit(f"line {number}: {kind.replace('_', ' ')}: {safe(message)}\n")
        else:
            sys.stderr.write(f"sinmonto: {kind.replace('_', ' ')}: {safe(message)}\n")
        return exit_code

    try:
        for number, text, unreadable in _events(args):
            if text is None:
                code = _worst(code, problem(number, "invalid_input", EXIT_INPUT,
                                            unreadable or ""))
                continue
            try:
                signal = build_signal(parse_json(text), text=text, now=clock.now(),
                                      index=number, deterministic=args.now is not None,
                                      payloads=args.payloads, decimal=args.decimal)
            except InputError as exc:
                code = _worst(code, problem(number, "invalid_input", EXIT_INPUT, str(exc)))
                continue
            store.take_saved()
            try:
                # Rules run user code: what they print goes to stderr.
                with contextlib.redirect_stdout(sys.stderr):
                    decision = engine.evaluate(signal)
            except FactSchemaError as exc:
                code = _worst(code, problem(number, "schema_violation", EXIT_INPUT, str(exc)))
                continue
            except (RuleEvaluationError, MaxDerivedDepthExceededError) as exc:
                code = _worst(code, problem(number, "rule_error", EXIT_RULE_ERRORS,
                                            f"{type(exc).__name__}: {exc}"))
                continue
            except Exception as exc:  # clock, store, stale context...
                code = _worst(code, problem(number, "runtime_error", EXIT_RUNTIME,
                                            f"{type(exc).__name__}: {exc}"))
                continue
            contexts = store.take_saved()
            if args.format == "json":
                emit(dumps(decision_record(decision, rules=rules, contexts=contexts),
                           pretty=not args.batch))
            else:
                emit(decision_text(decision, rules=rules, contexts=contexts)
                     + ("\n" if args.batch else ""))
            if decision.has_errors:
                code = _worst(code, EXIT_RULE_ERRORS)
            if decision.has_unknowns:
                code = _worst(code, EXIT_UNKNOWNS)
            if fail_on and any(e.effect_type in fail_on for e in decision.effects):
                code = _worst(code, EXIT_FAIL_ON)
    except InputError as exc:  # the input became unreadable midway
        sys.stderr.write(f"sinmonto: invalid input: {safe(str(exc))}\n")
        code = _worst(code, EXIT_INPUT)
    return code


def _quiet_stdout() -> None:
    """After a closed pipe: send what Python still flushes to /dev/null."""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]
    out = sys.stdout
    try:
        if args.command == "check":
            return _check(args, out)
        return _eval(args, out)
    except _Usage as exc:
        sys.stderr.write(f"sinmonto: {exc}\n")
        return EXIT_USAGE
    except PolicyError as exc:
        sys.stderr.write(f"sinmonto: invalid policy: {safe(str(exc))}\n")
        return EXIT_POLICY
    except InputError as exc:
        sys.stderr.write(f"sinmonto: invalid input: {safe(str(exc))}\n")
        return EXIT_INPUT
    except BrokenPipeError:
        _quiet_stdout()
        sys.stderr.write("sinmonto: runtime error: the output was closed\n")
        return EXIT_RUNTIME
    except (EngineError, OSError) as exc:  # e.g. the state file cannot be opened
        sys.stderr.write(f"sinmonto: runtime error: {type(exc).__name__}: {safe(str(exc))}\n")
        return EXIT_RUNTIME

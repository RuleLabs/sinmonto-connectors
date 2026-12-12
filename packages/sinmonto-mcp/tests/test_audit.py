"""The audit log: hash chain, stamps, retention (a bound on the number and on
the age of the records), durability, and its verification."""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import sys
import unittest
from decimal import Decimal
from unittest import mock

import _support  # noqa: F401
from _support import Workspace
from sinmonto import ManualClock

from sinmonto_mcp._audit import (
    DEFAULT_MAX_AGE_DAYS,
    DEFAULT_MAX_RECORDS,
    GENESIS,
    AuditLog,
    digest,
    plain,
    verify_chain,
)
from sinmonto_mcp._cli import main
from sinmonto_mcp._config import ConfigError, load_config

DAY = Decimal(86_400)


def _lines(path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


class AuditTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)
        self.path = self.ws.dir / "audit.jsonl"
        self.clock = ManualClock(Decimal(1_000_000))

    def log(self, **kwargs) -> AuditLog:
        kwargs.setdefault("fsync", False)
        return AuditLog(self.path, clock=self.clock, **kwargs)

    def write(self, log: AuditLog, n: int, start: int = 0) -> None:
        for i in range(start, start + n):
            log.write({"n": i})

    def numbers(self, path=None) -> list:
        return [r["n"] for r in _lines(path or self.path)]


class ChainTest(AuditTestCase):
    def test_each_line_is_chained_to_the_previous_one(self) -> None:
        self.write(self.log(), 4)
        raw = self.path.read_text().splitlines()
        self.assertEqual(json.loads(raw[0])["prev"], GENESIS)
        for before, line in zip(raw, raw[1:]):
            self.assertEqual(json.loads(line)["prev"], digest(before))
        report = verify_chain(self.path)
        self.assertEqual((report.lines, report.unchained, report.anchor, report.head,
                          report.problems), (4, 0, GENESIS, digest(raw[-1]), ()))

    def test_a_change_a_removal_an_insertion_or_a_swap_is_detected(self) -> None:
        self.write(self.log(), 5)
        original = self.path.read_text().splitlines()

        def check(lines: list[str], fragment: str) -> None:
            self.path.write_text("\n".join(lines) + "\n")
            problems = verify_chain(self.path).problems
            self.assertTrue(problems)
            self.assertTrue(any(fragment in p for p in problems), problems)

        changed = list(original)
        changed[2] = changed[2].replace('"n":2', '"n":7')
        check(changed, "audit.jsonl line 4: prev does not match")
        check(original[:2] + original[3:], "audit.jsonl line 3: prev does not match")
        check(original[:2] + [original[0]] + original[2:], "prev does not match")
        check([original[0], original[2], original[1]] + original[3:], "prev does not match")
        check(original + ["{not json"], "line 6: not a JSON object")

    def test_a_trimmed_start_keeps_the_chain_and_shows_its_anchor(self) -> None:
        self.write(self.log(), 4)
        lines = self.path.read_text().splitlines()
        self.path.write_text("\n".join(lines[2:]) + "\n")
        report = verify_chain(self.path)
        self.assertEqual((report.problems, report.anchor), ((), digest(lines[1])))

    def test_a_restart_continues_the_chain(self) -> None:
        self.write(self.log(), 2)
        self.write(self.log(), 2, start=2)
        self.assertEqual(verify_chain(self.path).problems, ())
        self.assertEqual(self.numbers(), [0, 1, 2, 3])

    def test_a_line_cut_by_a_crash_is_ended_and_reported_once(self) -> None:
        self.write(self.log(), 2)
        with open(self.path, "a") as f:
            f.write('{"prev":"abc","n":')  # a crash in the middle of a line
        self.write(self.log(), 2, start=2)
        report = verify_chain(self.path)
        self.assertEqual(report.problems, ("audit.jsonl line 3: not a JSON object",))
        self.assertEqual(report.lines, 5)
        lines = self.path.read_text().splitlines()
        self.assertEqual(json.loads(lines[3])["prev"], digest(lines[2]))

    def test_lines_of_0_1_before_the_chain_are_counted_apart(self) -> None:
        legacy = [json.dumps({"event": "decision", "n": i}) for i in range(2)]
        self.path.write_text("\n".join(legacy) + "\n")
        self.write(self.log(), 2)
        report = verify_chain(self.path)
        self.assertEqual((report.unchained, report.anchor, report.problems),
                         (2, digest(legacy[-1]), ()))
        with open(self.path, "a") as f:
            f.write(json.dumps({"n": "no prev"}) + "\n")
        self.assertEqual(verify_chain(self.path).problems,
                         ("audit.jsonl line 5: no valid prev digest",))

    def test_bytes_that_are_not_utf8_are_reported_not_fatal(self) -> None:
        self.write(self.log(), 1)
        with open(self.path, "ab") as f:
            f.write(b"\xff\xfe garbage\n")
        log = self.log()
        log.write({"n": 1})
        report = verify_chain(self.path)
        self.assertEqual(report.problems, ("audit.jsonl line 2: not a JSON object",))
        raw = self.path.read_bytes().split(b"\n")
        line2 = raw[1].decode("utf-8", "surrogateescape")
        self.assertEqual(json.loads(raw[2])["prev"], digest(line2))

    def test_the_log_sets_prev_and_time_itself(self) -> None:
        log = self.log()
        for key in ("prev", "time", "timestamp"):
            with self.subTest(key):
                with self.assertRaises(ValueError):
                    log.write({key: "forged"})
        self.assertFalse(self.path.exists() and self.path.read_text())

    def test_stamps_never_go_backwards(self) -> None:
        log = self.log()
        log.write({"n": 0})
        self.clock.set(Decimal(999_000))  # the clock goes back
        record = log.write({"n": 1})
        self.assertEqual(Decimal(record["timestamp"]), Decimal(1_000_000))
        # a new process reads the last stamp of the file
        self.assertEqual(Decimal(self.log().write({"n": 2})["timestamp"]), Decimal(1_000_000))

    def test_stamps_are_exact(self) -> None:
        self.clock.set(Decimal("1767225600.123456789"))
        record = self.log().write({"n": 0})
        self.assertEqual(record["timestamp"], "1767225600.123456789")
        self.assertEqual(record["time"], "2026-01-01T00:00:00.123Z")

    def test_plain_values_are_deterministic(self) -> None:
        values = {
            "decimal": Decimal("1.50"), "nan": float("nan"), "inf": float("-inf"),
            "bytes": b"\x00\xff", "set": {3, 1, 2}, "keys": {1: "a", "b": 2},
        }
        self.assertEqual(plain(values), {
            "decimal": "1.50", "nan": {"float": "nan"}, "inf": {"float": "-inf"},
            "bytes": {"bytes_base64": "AP8="}, "set": [1, 2, 3],
            "keys": {"mapping": [[1, "a"], ["b", 2]]}})


class RetentionTest(AuditTestCase):
    def test_defaults_are_finite(self) -> None:
        log = AuditLog(self.path)
        self.assertEqual((log.max_records, log.max_age, log.fsync), (10_000, 30 * DAY, True))
        self.assertEqual((DEFAULT_MAX_RECORDS, DEFAULT_MAX_AGE_DAYS), (10_000, 30))

    def test_count_rotation_keeps_at_most_two_files_and_the_chain(self) -> None:
        log = self.log(max_records=3)
        self.write(log, 3)
        self.assertFalse(log.archive.exists())
        self.write(log, 1, start=3)  # the 4th record rotates the file
        self.assertEqual((self.numbers(log.archive), self.numbers()), ([0, 1, 2], [3]))
        report = verify_chain(self.path)
        self.assertEqual((report.lines, report.anchor, report.problems), (4, GENESIS, ()))
        self.write(log, 6, start=4)  # rotates at 6 and at 9: the archive is replaced
        self.assertEqual((self.numbers(log.archive), self.numbers()), ([6, 7, 8], [9]))
        report = verify_chain(self.path)
        self.assertEqual((report.lines, report.problems), (4, ()))
        self.assertNotEqual(report.anchor, GENESIS)

    def test_count_survives_a_restart(self) -> None:
        self.write(self.log(max_records=3), 2)
        log = self.log(max_records=3)  # a new process: counts the existing lines
        self.write(log, 2, start=2)
        self.assertEqual((self.numbers(log.archive), self.numbers()), ([0, 1, 2], [3]))
        self.assertEqual(verify_chain(self.path).problems, ())

    def test_expired_records_are_removed_and_the_chain_stays_intact(self) -> None:
        log = self.log(max_records=100, max_age=Decimal(100))
        self.write(log, 2)                      # t = 1,000,000
        self.clock.set(Decimal(1_000_050))
        self.write(log, 1, start=2)             # nothing expired yet
        self.clock.set(Decimal(1_000_120))      # the first two are now 120 s old
        self.write(log, 1, start=3)
        self.assertEqual(self.numbers(), [2, 3])
        self.assertEqual(verify_chain(self.path).problems, ())
        self.clock.set(Decimal(1_001_000))
        self.write(log, 1, start=4)
        self.assertEqual(self.numbers(), [4])
        self.assertEqual(verify_chain(self.path).problems, ())

    def test_age_is_compared_exactly(self) -> None:
        # A line is expired when it is older than max_age, to the last digit:
        # at 10**6 seconds, a float cannot tell these instants apart. The
        # writes are spaced so that a sweep is due (every max_age / 10).
        a = Decimal("1000000.000000001")
        max_age = Decimal("0.000000001")
        for label, last, kept in (("exactly max_age old", a + max_age, [0, 1, 2]),
                                  ("1e-19 s older", a + max_age + Decimal("1e-19"), [1, 2])):
            with self.subTest(label):
                path = self.ws.dir / f"{label}.jsonl"
                log = AuditLog(path, clock=self.clock, max_age=max_age, fsync=False)
                for n, now in enumerate((a, a + max_age / 2, last)):
                    self.clock.set(now)
                    log.write({"n": n})
                self.assertEqual(self.numbers(path), kept)
                self.assertEqual(verify_chain(path).problems, ())

    def test_fully_expired_archive_is_deleted(self) -> None:
        log = self.log(max_records=2, max_age=Decimal(100))
        self.write(log, 3)                      # archive: 0, 1 ; current: 2
        self.assertTrue(log.archive.exists())
        self.clock.set(Decimal(1_000_500))
        self.write(log, 1, start=3)
        self.assertFalse(log.archive.exists())
        self.assertEqual(self.numbers(), [3])
        self.assertEqual(verify_chain(self.path).problems, ())

    def test_sweep_runs_at_most_every_tenth_of_max_age(self) -> None:
        log = self.log(max_records=100, max_age=Decimal(100))
        self.write(log, 1)                      # sweep at t0, next one due at t0 + 10
        self.clock.set(Decimal(1_000_105))      # record 0 is expired...
        self.write(log, 1, start=1)             # ...and removed
        self.assertEqual(self.numbers(), [1])
        self.clock.set(Decimal(1_000_206))      # record 1 is expired, but the
        self.clock.set(Decimal(1_000_108))      # clock is read at 108: no sweep due
        self.write(log, 1, start=2)
        self.assertEqual(self.numbers(), [1, 2])
        self.clock.set(Decimal(1_000_206))      # 101 s after the sweep: 1 expired
        self.write(log, 1, start=3)
        self.assertEqual(self.numbers(), [2, 3])

    def test_unreadable_lines_go_only_with_a_later_expired_line(self) -> None:
        self.path.write_text("not json\n")
        log = self.log(max_records=100, max_age=Decimal(100))
        self.write(log, 1)
        self.assertEqual(self.path.read_text().splitlines()[0], "not json")
        self.clock.set(Decimal(1_000_500))
        self.write(log, 1, start=1)
        self.assertEqual(self.numbers(), [1])  # removed with record 0, expired

    @unittest.skipIf(sys.platform == "win32", "POSIX permissions")
    def test_files_are_private_to_their_owner(self) -> None:
        log = self.log(max_records=100, max_age=Decimal(100))
        self.write(log, 2)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode) & 0o077, 0)
        self.clock.set(Decimal(1_000_500))
        self.write(log, 1, start=2)  # rewritten by the sweep
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode) & 0o077, 0)
        self.assertFalse(self.path.with_name("audit.jsonl.tmp").exists())

    def test_invalid_arguments(self) -> None:
        for kwargs in ({"max_records": 0}, {"max_records": True}, {"max_records": 1.5},
                       {"max_age": Decimal(0)}, {"max_age": Decimal("Infinity")},
                       {"max_age": Decimal("NaN")}, {"max_age": 30}, {"fsync": 1}):
            with self.subTest(kwargs):
                with self.assertRaises(ValueError):
                    AuditLog(self.path, **kwargs)


class DurabilityTest(AuditTestCase):
    def test_fsync_always_and_never(self) -> None:
        for fsync, expected in ((True, True), (False, False)):
            with self.subTest(fsync=fsync):
                path = self.ws.dir / f"durable-{fsync}.jsonl"
                with mock.patch("sinmonto_mcp._audit.os.fsync") as synced:
                    AuditLog(path, clock=self.clock, fsync=fsync).write({"n": 0})
                self.assertEqual(synced.called, expected)


class VerifyCommandTest(AuditTestCase):
    def run_main(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_exit_codes(self) -> None:
        self.write(self.log(), 3)
        code, out, err = self.run_main("verify-audit", str(self.path))
        head = digest(self.path.read_text().splitlines()[-1])
        self.assertEqual(code, 0)
        self.assertIn(f"head: {head}", out)
        self.assertIn("chained from: start of the log", out)
        self.assertIn("intact", err)
        lines = self.path.read_text().splitlines()
        self.path.write_text("\n".join([lines[0], lines[2]]) + "\n")
        code, out, err = self.run_main("verify-audit", str(self.path))
        self.assertEqual(code, 1)
        self.assertIn("audit.jsonl line 2: prev does not match the previous line", out)
        code, out, err = self.run_main("verify-audit", str(self.ws.dir / "missing.jsonl"))
        self.assertEqual(code, 2)


class AuditConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)

    def write(self, audit: str) -> None:
        self.ws.config.write_text(
            "[policy]\npath = 'p.py'\n[audit]\npath = 'a.jsonl'\n" + audit +
            "[[upstream]]\nname = 'x'\ncommand = 'c'\n")

    def test_defaults(self) -> None:
        self.write("")
        config = load_config(self.ws.config)
        self.assertEqual((config.audit_max_records, config.audit_max_age, config.audit_fsync),
                         (10_000, 30 * DAY, True))

    def test_values_and_errors(self) -> None:
        self.write("max_records = 500\nmax_age_days = 0.1\n")
        config = load_config(self.ws.config)
        self.assertEqual((config.audit_max_records, config.audit_max_age), (500, Decimal(8640)))
        for bad in ("max_records = 0\n", "max_records = 'many'\n", "max_records = 1.5\n",
                    "max_age_days = 0\n", "max_age_days = -1\n", "max_age_days = inf\n",
                    "max_age_days = nan\n", "max_age_days = true\n", "fsync = true\n"):
            with self.subTest(bad):
                self.write(bad)
                with self.assertRaises(ConfigError):
                    load_config(self.ws.config)


if __name__ == "__main__":
    unittest.main()

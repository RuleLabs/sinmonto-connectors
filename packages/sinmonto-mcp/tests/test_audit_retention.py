"""Retention of the audit log: a bound on the number and on the age of the
records (sinmonto constitution: every store of DecisionTrace has one)."""

from __future__ import annotations

import json
import os
import stat
import sys
import unittest
from decimal import Decimal

import anyio

import _support  # noqa: F401
from _support import Workspace, guard_client
from sinmonto import ManualClock

from sinmonto_mcp._audit import DEFAULT_MAX_AGE_DAYS, DEFAULT_MAX_RECORDS, AuditLog
from sinmonto_mcp._config import ConfigError, load_config

DAY = Decimal(86_400)


def _lines(path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


class AuditRetentionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)
        self.path = self.ws.dir / "audit.jsonl"
        self.clock = ManualClock(Decimal(1_000_000))

    def log(self, **kwargs) -> AuditLog:
        return AuditLog(self.path, clock=self.clock, **kwargs)

    def write(self, log: AuditLog, n: int, start: int = 0) -> None:
        for i in range(start, start + n):
            log.write({"n": i, "timestamp": str(self.clock.now())})

    def test_defaults_are_finite(self) -> None:
        log = AuditLog(self.path)
        self.assertEqual((log.max_records, log.max_age), (10_000, 30 * DAY))
        self.assertEqual((DEFAULT_MAX_RECORDS, DEFAULT_MAX_AGE_DAYS), (10_000, 30))

    def test_count_rotation_keeps_at_most_two_files(self) -> None:
        log = self.log(max_records=3)
        self.write(log, 3)
        self.assertFalse(log.archive.exists())
        self.write(log, 1, start=3)  # the 4th record rotates the file
        self.assertEqual([r["n"] for r in _lines(log.archive)], [0, 1, 2])
        self.assertEqual([r["n"] for r in _lines(self.path)], [3])
        self.write(log, 6, start=4)  # rotates at 6 and at 9: the archive is replaced
        self.assertEqual([r["n"] for r in _lines(log.archive)], [6, 7, 8])
        self.assertEqual([r["n"] for r in _lines(self.path)], [9])
        self.assertLessEqual(len(_lines(log.archive)) + len(_lines(self.path)), 6)

    def test_count_survives_a_restart(self) -> None:
        self.write(self.log(max_records=3), 2)
        log = self.log(max_records=3)  # a new process: counts the existing lines
        self.write(log, 2, start=2)
        self.assertEqual([r["n"] for r in _lines(log.archive)], [0, 1, 2])
        self.assertEqual([r["n"] for r in _lines(self.path)], [3])

    def test_expired_records_are_removed_with_the_injected_clock(self) -> None:
        log = self.log(max_records=100, max_age=Decimal(100))
        self.write(log, 2)                      # t = 1,000,000
        self.clock.set(Decimal(1_000_050))
        self.write(log, 1, start=2)             # t = 1,000,050: nothing expired yet
        self.clock.set(Decimal(1_000_120))      # first two are now 120 s old
        self.write(log, 1, start=3)
        self.assertEqual([r["n"] for r in _lines(self.path)], [2, 3])
        self.clock.set(Decimal(1_001_000))
        self.write(log, 1, start=4)
        self.assertEqual([r["n"] for r in _lines(self.path)], [4])

    def test_fully_expired_archive_is_deleted(self) -> None:
        log = self.log(max_records=2, max_age=Decimal(100))
        self.write(log, 3)                      # archive: 0, 1 ; current: 2
        self.assertTrue(log.archive.exists())
        self.clock.set(Decimal(1_000_500))
        self.write(log, 1, start=3)
        self.assertFalse(log.archive.exists())
        self.assertEqual([r["n"] for r in _lines(self.path)], [3])

    def test_sweep_runs_at_most_every_tenth_of_max_age(self) -> None:
        log = self.log(max_records=100, max_age=Decimal(100))
        self.write(log, 1)                      # sweep at t0, next one due at t0 + 10
        self.clock.set(Decimal(1_000_105))      # record 0 is expired...
        self.write(log, 1, start=1)             # ...and removed: 105 s since last sweep
        self.assertEqual([r["n"] for r in _lines(self.path)], [1])
        self.clock.set(Decimal(1_000_108))      # 3 s later: no sweep
        log.write({"n": "old", "timestamp": "1"})
        self.write(log, 1, start=2)
        self.assertEqual([r["n"] for r in _lines(self.path)], [1, "old", 2])
        self.clock.set(Decimal(1_000_116))      # 11 s after the sweep: due again
        self.write(log, 1, start=3)
        self.assertEqual([r["n"] for r in _lines(self.path)], [1, 2, 3])

    def test_unreadable_lines_are_kept(self) -> None:
        self.path.write_text("not json\n" + json.dumps({"timestamp": "1"}) + "\n")
        log = self.log(max_records=100, max_age=Decimal(100))
        self.write(log, 1)
        self.assertEqual(self.path.read_text().splitlines()[0], "not json")
        self.assertEqual(len(self.path.read_text().splitlines()), 2)

    @unittest.skipIf(sys.platform == "win32", "POSIX permissions")
    def test_rewritten_file_keeps_mode_0600(self) -> None:
        log = self.log(max_records=100, max_age=Decimal(100))
        self.write(log, 2)
        self.clock.set(Decimal(1_000_500))
        self.write(log, 1, start=2)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode) & 0o077, 0)
        self.assertFalse(self.path.with_name("audit.jsonl.tmp").exists())

    def test_invalid_limits(self) -> None:
        for kwargs in ({"max_records": 0}, {"max_records": True}, {"max_records": 1.5},
                       {"max_age": Decimal(0)}, {"max_age": Decimal("Infinity")},
                       {"max_age": 30}):
            with self.subTest(kwargs):
                with self.assertRaises(ValueError):
                    AuditLog(self.path, **kwargs)


class AuditRetentionConfigTest(unittest.TestCase):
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
        self.assertEqual((config.audit_max_records, config.audit_max_age), (10_000, 30 * DAY))

    def test_values_and_errors(self) -> None:
        self.write("max_records = 500\nmax_age_days = 0.5\n")
        config = load_config(self.ws.config)
        self.assertEqual((config.audit_max_records, config.audit_max_age), (500, DAY / 2))
        for bad in ("max_records = 0\n", "max_records = 'many'\n", "max_records = 1.5\n",
                    "max_age_days = 0\n", "max_age_days = -1\n", "max_age_days = inf\n",
                    "max_age_days = nan\n", "max_age_days = true\n"):
            with self.subTest(bad):
                self.write(bad)
                with self.assertRaises(ConfigError):
                    load_config(self.ws.config)


class AuditRetentionIntegrationTest(unittest.TestCase):
    def test_guard_rotates_its_audit_log(self) -> None:
        ws = Workspace()
        self.addCleanup(ws.cleanup)
        config = ws.write_config()
        config.write_text(config.read_text().replace(
            "[approval]", "max_records = 2\n[approval]"))

        async def run() -> None:
            async with guard_client(config) as client:
                for i in range(5):
                    await client.call_tool("read_file", {"path": f"/f{i}"})
        anyio.run(run)
        archive = ws.audit.with_name("audit.jsonl.1")
        self.assertEqual(len(_lines(archive)), 2)
        self.assertEqual(len(_lines(ws.audit)), 1)
        self.assertEqual(len(ws.upstream_calls()), 5)


if __name__ == "__main__":
    unittest.main()

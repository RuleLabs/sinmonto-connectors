"""The README shows real files and real output of the command."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from _support import EXAMPLES, PACKAGE, run

README = PACKAGE / "README.md"
README_FR = PACKAGE / "README.fr.md"


def blocks(path: Path, language: str) -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", path.read_text(encoding="utf-8"), re.S)


class ReadmeTest(unittest.TestCase):
    def test_code_blocks_are_identical_in_both_languages(self) -> None:
        en = re.findall(r"```[a-z]*\n.*?```", README.read_text(encoding="utf-8"), re.S)
        fr = re.findall(r"```[a-z]*\n.*?```", README_FR.read_text(encoding="utf-8"), re.S)
        self.assertEqual(en, fr)

    def test_quick_start_event_and_outputs(self) -> None:
        self.assertEqual(blocks(README, "json")[0],
                         (EXAMPLES / "events" / "reading.json").read_text())
        command = blocks(README, "bash")[1].splitlines()[1].split()
        self.assertEqual(command[:2], ["sinmonto", "eval"])
        text = run(*command[1:])
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertEqual(blocks(README, "text")[0], text.stdout)
        as_json = run(*[a for a in command[1:] if a not in ("--format", "text")])
        self.assertEqual(as_json.returncode, 0, as_json.stderr)
        self.assertEqual(blocks(README, "json")[1], as_json.stdout)

    def test_batch_error_line(self) -> None:
        done = run("eval", "examples/policies/iot_overheat.py", "--batch",
                   input='{"entity_id": "s"}\n[1]\n')
        self.assertEqual(blocks(README, "json")[2], done.stdout.splitlines()[1] + "\n")

    def test_shell_and_node_examples_are_the_files(self) -> None:
        (script,) = [b for b in blocks(README, "bash") if b.startswith("#!/usr/bin/env bash")]
        self.assertEqual(script, (EXAMPLES / "shell" / "ci_gate.sh").read_text())
        self.assertEqual(blocks(README, "js")[0], (EXAMPLES / "node" / "stream.mjs").read_text())
        self.assertEqual(blocks(README, "text")[1].splitlines(), [
            "sensor-12 v1: no effect", "sensor-12 v2: ALERT", "sensor-12 v3: ALERT",
            "sensor-12 v4: ALERT, MAINTENANCE"])  # the Node test checks this output

    def test_documented_options_exist(self) -> None:
        options = blocks(README, "text")[2]
        help_text = run("eval", "--help").stdout + run("check", "--help").stdout
        for option in sorted(set(re.findall(r"--[a-z-]+", options))):
            with self.subTest(option=option):
                self.assertIn(option, help_text + run("--help").stdout)
        for option in ("--payloads", "--decimal", "--max-event-bytes", "--fail-on"):
            self.assertIn(option, options)
        self.assertNotIn("--omit-trace-id", options + help_text)
        self.assertIn("6  runtime error", run("--help").stdout)
        self.assertIn("7  unknowns", run("--help").stdout)


if __name__ == "__main__":
    unittest.main()

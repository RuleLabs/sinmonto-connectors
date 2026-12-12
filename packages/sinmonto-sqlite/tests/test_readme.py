"""The Python examples of the README run as written."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: F401

README = Path(__file__).resolve().parents[1] / "README.md"
README_FR = README.with_name("README.fr.md")


def python_blocks(path: Path) -> list[str]:
    return re.findall(r"```python\n(.*?)```", path.read_text(encoding="utf-8"), re.S)


class ReadmeTest(unittest.TestCase):
    def test_usage_example_runs_and_state_survives(self) -> None:
        block = python_blocks(README)[0]
        self.assertEqual(block, python_blocks(README_FR)[0])
        tmp = tempfile.mkdtemp(prefix="sinmonto-sqlite-readme-")
        cwd = os.getcwd()
        os.chdir(tmp)
        try:
            first: dict = {}
            exec(compile(block, "README.md", "exec"), first)
            second: dict = {}
            exec(compile(block, "README.md", "exec"), second)
            contexts = second["contexts"]  # the example's own stores
            self.assertEqual(contexts.get_latest("sensor-12").values["alerts"], 2)
            self.assertEqual(second["decision"].context_version, 2)
            self.assertEqual(len(second["facts"].query("sensor-12")), 2)
            for scope in (first, second):
                scope["contexts"].close()
                scope["facts"].close()
        finally:
            os.chdir(cwd)
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

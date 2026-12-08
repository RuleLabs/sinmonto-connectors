"""sinmonto-cli imports from sinmonto only names of ``sinmonto.__all__``, and
otherwise only the standard library (sinmonto-sqlite is optional)."""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

import _support  # noqa: F401
from _support import EXAMPLES
from sinmonto_conformance.public_api import sinmonto_import_violations

import sinmonto_cli

PACKAGE_DIR = Path(sinmonto_cli.__file__).resolve().parent


class PublicApiTest(unittest.TestCase):
    def test_only_public_sinmonto_names_are_imported(self) -> None:
        self.assertEqual(sinmonto_import_violations(PACKAGE_DIR), [])
        self.assertEqual(sinmonto_import_violations(EXAMPLES), [])

    def test_only_standard_library_at_runtime(self) -> None:
        allowed = set(sys.stdlib_module_names) | {"sinmonto", "sinmonto_cli", "sinmonto_sqlite"}
        for source in PACKAGE_DIR.rglob("*.py"):
            tree = ast.parse(source.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                for name in names:
                    with self.subTest(source=source.name, module=name):
                        self.assertIn(name.split(".")[0], allowed)

    def test_sinmonto_sqlite_is_imported_lazily(self) -> None:
        source = (PACKAGE_DIR / "_cli.py").read_text(encoding="utf-8")
        top_level = [n for n in ast.parse(source).body
                     if isinstance(n, (ast.Import, ast.ImportFrom))]
        self.assertFalse(any("sinmonto_sqlite" in ast.dump(n) for n in top_level))


if __name__ == "__main__":
    unittest.main()

"""sinmonto-sqlite imports from sinmonto only names of ``sinmonto.__all__``,
and has no third-party runtime dependency."""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

import _support  # noqa: F401
from sinmonto_conformance.public_api import sinmonto_import_violations

import sinmonto_sqlite

PACKAGE_DIR = Path(sinmonto_sqlite.__file__).resolve().parent


class PublicApiTest(unittest.TestCase):
    def test_only_public_sinmonto_names_are_imported(self) -> None:
        self.assertEqual(sinmonto_import_violations(PACKAGE_DIR), [])

    def test_the_checker_sees_violations(self) -> None:
        bad = Path(self.id().replace(".", "_") + ".py")
        tmp = Path(__file__).parent / "_tmp_bad_pkg"
        tmp.mkdir(exist_ok=True)
        try:
            (tmp / bad).write_text(
                "from sinmonto import Fact, _freeze\n"
                "from sinmonto._core import Fact\n"
                "import sinmonto._engine\n"
                "import sinmonto\nsinmonto._context\n"
                "from sinmonto.codec import encode, _enc\n"
                "sinmonto.codec._dumps\n"
                "from sinmonto import codec\nfrom sinmonto.codec import CodecError\n"
                "sinmonto.codec.decode\n",
                encoding="utf-8",
            )
            self.assertEqual(len(sinmonto_import_violations(tmp)), 6)
        finally:
            for f in tmp.iterdir():
                f.unlink()
            tmp.rmdir()

    def test_only_standard_library_and_sinmonto_are_imported(self) -> None:
        stdlib = set(sys.stdlib_module_names)
        for source in PACKAGE_DIR.rglob("*.py"):
            tree = ast.parse(source.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                for name in names:
                    top = name.split(".")[0]
                    with self.subTest(source=source.name, module=name):
                        self.assertTrue(top in stdlib or top == "sinmonto", name)

    def test_public_names(self) -> None:
        self.assertEqual(sorted(sinmonto_sqlite.__all__), sorted([
            "__version__", "SCHEMA_VERSION", "SQLiteContextStore", "SQLiteFactStore",
            "UnreadableRow", "verify",
        ]))


if __name__ == "__main__":
    unittest.main()

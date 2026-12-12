"""sinmonto-mcp imports from sinmonto only names of ``sinmonto.__all__``."""

from __future__ import annotations

import unittest
from pathlib import Path

import _support  # noqa: F401
from _support import EXAMPLES
from sinmonto_conformance.public_api import sinmonto_import_violations

import sinmonto_mcp

PACKAGE_DIR = Path(sinmonto_mcp.__file__).resolve().parent


class PublicApiTest(unittest.TestCase):
    def test_only_public_sinmonto_names_are_imported(self) -> None:
        self.assertEqual(sinmonto_import_violations(PACKAGE_DIR), [])

    def test_example_policies_use_only_public_names(self) -> None:
        self.assertEqual(sinmonto_import_violations(EXAMPLES), [])

    def test_public_names(self) -> None:
        self.assertEqual(sorted(sinmonto_mcp.__all__), sorted([
            "__version__", "ALLOW", "DENY", "REQUIRE_APPROVAL", "TOOL_CALL", "VERDICT",
            "allow", "deny", "require_approval", "allow_rule", "deny_rule",
            "approval_rule", "calls", "exposed_tools",
        ]))
        self.assertEqual(sinmonto_mcp.__version__, "0.2.0")


if __name__ == "__main__":
    unittest.main()

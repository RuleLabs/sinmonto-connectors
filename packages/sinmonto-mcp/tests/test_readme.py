"""The README snippets and the example configuration work as documented."""

from __future__ import annotations

import os
import re
import stat
import sys
import unittest
from pathlib import Path

import _support  # noqa: F401
from _support import EXAMPLES, Workspace

from sinmonto_mcp import ALLOW, DENY, REQUIRE_APPROVAL
from sinmonto_mcp._audit import AuditLog
from sinmonto_mcp._config import load_config
from sinmonto_mcp._guard import Guard, ToolCall
from sinmonto_mcp._schema import tool_spec

PACKAGE = Path(__file__).resolve().parents[1]
README = PACKAGE / "README.md"
README_FR = PACKAGE / "README.fr.md"

_PATH = {"type": "string"}
#: tools of a filesystem server, with the shape of their input schemas
FILESYSTEM = {
    "read_text_file": {"type": "object", "properties": {"path": _PATH}, "required": ["path"]},
    "list_directory": {"type": "object", "properties": {"path": _PATH}, "required": ["path"]},
    "write_file": {"type": "object", "properties": {"path": _PATH, "content": _PATH},
                   "required": ["path", "content"]},
    "edit_file": {"type": "object", "properties": {"path": _PATH, "edits": {"type": "array"}},
                  "required": ["path", "edits"]},
    "move_file": {"type": "object", "properties": {"source": _PATH, "destination": _PATH},
                  "required": ["source", "destination"]},
    "delete_everything": {"type": "object"},
}


def blocks(path: Path, language: str) -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", path.read_text(encoding="utf-8"), re.S)


class ReadmeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)

    def test_snippets_are_identical_in_both_languages(self) -> None:
        def code(block: str) -> str:  # shell comments are translated
            return "\n".join(re.sub(r"\s+#.*$", "", line) for line in block.splitlines())

        for language in ("python", "toml", "json", "bash"):
            with self.subTest(language=language):
                self.assertEqual([code(b) for b in blocks(README, language)],
                                 [code(b) for b in blocks(README_FR, language)])
        # the first text block is the (translated) diagram; the refusal is not
        self.assertEqual(blocks(README, "text")[1:], blocks(README_FR, "text")[1:])

    def test_policy_and_configuration_snippets(self) -> None:
        (policy,) = blocks(README, "python")
        (config_text,) = blocks(README, "toml")
        (self.ws.dir / "policy.py").write_text(policy, encoding="utf-8")
        self.ws.config.write_text(config_text, encoding="utf-8")
        config = load_config(self.ws.config)
        self.assertEqual(config.policy_path, self.ws.dir.resolve() / "policy.py")
        self.assertEqual(config.upstreams[0].command, "npx")
        specs = [tool_spec(name, "filesystem", name, schema)
                 for name, schema in FILESYSTEM.items()]
        guard = Guard(config, specs)

        def decide(tool: str, **arguments: object):  # noqa: ANN202
            return guard.begin(ToolCall(tool, "filesystem", tool, arguments))

        def verdict(tool: str, **arguments: object) -> str:
            return decide(tool, **arguments).record["policy_verdict"]

        w = "/home/me/project"
        self.assertEqual(verdict("read_text_file", path="/x"), ALLOW)
        self.assertEqual(verdict("write_file", path=f"{w}/a.txt", content=""), ALLOW)
        self.assertEqual(verdict("write_file", path=f"{w}/../../etc/passwd", content=""), DENY)
        self.assertEqual(verdict("edit_file", path="/etc/passwd", edits=[]), DENY)
        self.assertEqual(verdict("move_file", source=f"{w}/a", destination=f"{w}/b"),
                         REQUIRE_APPROVAL)
        self.assertEqual(verdict("delete_everything"), DENY)  # default verdict
        message = decide("write_file", path="/etc/passwd", content="x").message
        self.assertEqual(message, blocks(README, "text")[1].strip())

    def test_example_configuration_is_valid(self) -> None:
        config = load_config(EXAMPLES / "guard.toml")
        self.assertTrue(config.policy_path.is_file())
        self.assertEqual(config.default_verdict, DENY)
        self.assertTrue(config.redact_arguments)
        self.assertTrue(config.audit_fsync)

    @unittest.skipIf(sys.platform == "win32", "POSIX permissions")
    def test_audit_file_is_created_with_mode_0600(self) -> None:
        log = AuditLog(self.ws.dir / "logs" / "audit.jsonl")
        log.write({"event": "test"})
        mode = stat.S_IMODE(os.stat(log.path).st_mode)
        self.assertEqual(mode & 0o077, 0)


if __name__ == "__main__":
    unittest.main()

"""The example policies behave as documented."""

from __future__ import annotations

import os
import unittest
from typing import Any

import _support  # noqa: F401
from _support import EXAMPLES, Workspace

from sinmonto_mcp import ALLOW, DENY, REQUIRE_APPROVAL
from sinmonto_mcp._config import load_config
from sinmonto_mcp._guard import Guard, ToolCall

POLICIES = EXAMPLES / "policies"


class _ExampleCase(unittest.TestCase):
    policy = ""
    settings: dict[str, Any] = {}

    def setUp(self) -> None:
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)
        self.guard = Guard(load_config(self.ws.write_config(
            policy=POLICIES / self.policy, settings=self.settings)))

    def verdict(self, tool: str, **arguments: Any) -> str:
        evaluation = self.guard.evaluate(ToolCall(tool, "up", tool, arguments))
        return self.guard.finish(evaluation, None).record["policy_verdict"]


class WorkdirWritesTest(_ExampleCase):
    policy = "workdir_writes.py"

    def setUp(self) -> None:
        self.workdir = os.path.realpath(Workspace().dir)
        self.settings = {"workdir": self.workdir}
        super().setUp()

    def test_writes(self) -> None:
        w = self.workdir
        cases = [
            ("write_file", {"path": f"{w}/notes.txt"}, ALLOW),
            ("write_file", {"path": "notes.txt"}, ALLOW),          # relative to workdir
            ("write_file", {"path": f"{w}/../escape.txt"}, DENY),
            ("write_file", {"path": "/etc/passwd"}, DENY),
            ("write_file", {"path": f"{w}-other/x"}, DENY),       # prefix trick
            ("move_file", {"source": f"{w}/a", "destination": "/tmp/b"}, DENY),
            ("move_file", {"source": f"{w}/a", "destination": f"{w}/b"}, ALLOW),
            ("edit_file", {}, DENY),
            ("read_file", {"path": "/anywhere"}, ALLOW),
            ("unknown_tool", {"path": f"{w}/x"}, DENY),           # default verdict
        ]
        for tool, args, expected in cases:
            with self.subTest(tool=tool, args=args):
                self.assertEqual(self.verdict(tool, **args), expected)

    def test_symlink_out_of_the_workdir_is_refused(self) -> None:
        link = os.path.join(self.workdir, "link")
        os.symlink("/etc", link)
        self.assertEqual(self.verdict("write_file", path=f"{link}/passwd"), DENY)


class DestructiveCommandsTest(_ExampleCase):
    policy = "destructive_commands.py"
    settings = {"command_tools": ["run_command"], "command_argument": "command"}

    def test_commands(self) -> None:
        cases = [
            ("ls -la", ALLOW),
            ("git status", ALLOW),
            ("rm -rf /", DENY),
            ("rm -rf ~", DENY),
            ("sudo mkfs.ext4 /dev/sda1", DENY),
            ("dd if=/dev/zero of=/dev/sda", DENY),
            ("rm -rf build/", REQUIRE_APPROVAL),
            ("rm -f notes.txt", REQUIRE_APPROVAL),
            ("git push --force origin main", REQUIRE_APPROVAL),
            ("git push -f", REQUIRE_APPROVAL),
            ("git reset --hard HEAD~3", REQUIRE_APPROVAL),
            ("psql -c 'DROP TABLE users'", REQUIRE_APPROVAL),
            ("kubectl delete pod web-1", REQUIRE_APPROVAL),
            ("terraform destroy", REQUIRE_APPROVAL),
            ("chmod -R 777 .", REQUIRE_APPROVAL),
        ]
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.verdict("run_command", command=command), expected)


class DestructiveCommandsStrictTest(_ExampleCase):
    policy = "destructive_commands.py"
    settings = {"other_commands": "require_approval"}

    def test_every_other_command_needs_approval(self) -> None:
        self.assertEqual(self.verdict("run_command", command="ls"), REQUIRE_APPROVAL)
        self.assertEqual(self.verdict("run_command", command="rm -rf /"), DENY)


class OutboundDataTest(_ExampleCase):
    policy = "outbound_data.py"
    settings = {"network_tools": ["fetch"], "allowed_hosts": ["docs.python.org"]}

    def test_hosts(self) -> None:
        cases = [
            ("https://docs.python.org/3/library/", ALLOW),
            ("https://DOCS.python.org./x", ALLOW),
            ("https://evil.example/?data=secret", DENY),
            ("https://docs.python.org.evil.example/", DENY),
            ("https://sub.docs.python.org/", DENY),             # no subdomains
            ("https://user:pw@docs.python.org/", DENY),
            ("ftp://docs.python.org/", DENY),
            ("file:///etc/passwd", DENY),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                self.assertEqual(self.verdict("fetch", url=url), expected)
        self.assertEqual(self.verdict("fetch"), DENY)


class SuspendAfterDenialsTest(_ExampleCase):
    policy = "suspend_after_denials.py"
    settings = {"max_denials": 2}

    def test_suspension(self) -> None:
        # No rule allows anything here: each call is denied by default, and the
        # third one by the suspension rule.
        first, second = self.verdict("any"), self.verdict("any")
        self.assertEqual((first, second), (DENY, DENY))
        evaluation = self.guard.evaluate(ToolCall("any", "up", "any", {}))
        self.assertEqual(evaluation.resolution.reasons[0].rule_id, "suspended_session")
        self.assertEqual(self.guard.context_store.get_latest("default").values["denials"], 2)


if __name__ == "__main__":
    unittest.main()

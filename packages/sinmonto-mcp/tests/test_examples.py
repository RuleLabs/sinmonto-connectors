"""The example policies behave as documented.

The tools are declared with a permissive input schema (any argument, any
type), like a server that publishes loose schemas: the policies' own checks
of their arguments are what is tested.
"""

from __future__ import annotations

import os
import unittest
from typing import Any

import _support  # noqa: F401
from _support import EXAMPLES, Workspace

from sinmonto_mcp import ALLOW, DENY, REQUIRE_APPROVAL
from sinmonto_mcp._config import load_config
from sinmonto_mcp._guard import Guard, StartupError, ToolCall
from sinmonto_mcp._schema import tool_spec

POLICIES = EXAMPLES / "policies"
LOOSE = {"type": "object", "additionalProperties": True}


def loose(*names: str) -> list[Any]:
    return [tool_spec(name, "up", name, LOOSE) for name in names]


class _ExampleCase(unittest.TestCase):
    policy = ""
    tools: tuple[str, ...] = ()
    settings: dict[str, Any] = {}

    def setUp(self) -> None:
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)
        self.guard = self.make_guard(self.settings)

    def make_guard(self, settings: dict[str, Any], tools: tuple[str, ...] | None = None
                   ) -> Guard:
        config = load_config(self.ws.write_config(policy=POLICIES / self.policy,
                                                  settings=settings))
        return Guard(config, loose(*(tools if tools is not None else self.tools)))

    def verdict(self, tool: str, guard: Guard | None = None, **arguments: Any) -> str:
        outcome = (guard or self.guard).begin(ToolCall(tool, "up", tool, arguments))
        return outcome.record["policy_verdict"]


class WorkdirWritesTest(_ExampleCase):
    policy = "workdir_writes.py"
    tools = ("read_file", "write_file", "edit_file", "move_file", "delete_file")

    def setUp(self) -> None:
        self.workdir = os.path.realpath(Workspace().dir)
        self.settings = {"workdir": self.workdir}
        super().setUp()

    def test_writes(self) -> None:
        w = self.workdir
        cases = [
            ("write_file", {"path": f"{w}/notes.txt"}, ALLOW),
            ("write_file", {"path": "notes.txt"}, ALLOW),          # relative to workdir
            ("write_file", {"path": f"{w}/a/../b"}, ALLOW),
            ("write_file", {"path": f"{w}/../escape.txt"}, DENY),
            ("write_file", {"path": "/etc/passwd"}, DENY),
            ("write_file", {"path": f"{w}-other/x"}, DENY),       # prefix trick
            ("write_file", {"path": "~/x"}, DENY),                # the server may expand ~
            ("write_file", {"path": [f"{w}/x"]}, DENY),           # not a string
            ("write_file", {"path": f"{w}/x\x00y"}, DENY),
            ("write_file", {"path": ""}, DENY),
            ("move_file", {"source": f"{w}/a", "destination": "/tmp/b"}, DENY),
            ("move_file", {"source": f"{w}/a", "destination": f"{w}/b"}, ALLOW),
            ("edit_file", {}, DENY),
            ("read_file", {"path": "/anywhere"}, ALLOW),
            ("delete_file", {"path": f"{w}/x"}, DENY),             # not listed: default
        ]
        for tool, args, expected in cases:
            with self.subTest(tool=tool, args=args):
                self.assertEqual(self.verdict(tool, **args), expected)

    def test_symlink_out_of_the_workdir_is_refused(self) -> None:
        link = os.path.join(self.workdir, "link")
        os.symlink("/etc", link)
        self.assertEqual(self.verdict("write_file", path=f"{link}/passwd"), DENY)

    def test_the_root_directory_as_workdir(self) -> None:
        guard = self.make_guard({"workdir": "/"})
        self.assertEqual(self.verdict("write_file", guard, path="/etc/x"), ALLOW)

    def test_tools_the_server_does_not_expose_are_ignored(self) -> None:
        guard = self.make_guard(self.settings, tools=("read_text_file",))
        self.assertEqual(self.verdict("read_text_file", guard, path="/x"), ALLOW)

    def test_workdir_must_be_absolute(self) -> None:
        with self.assertRaises(StartupError):
            self.make_guard({"workdir": "relative/dir"})


class DestructiveCommandsTest(_ExampleCase):
    policy = "destructive_commands.py"
    tools = ("run_command",)
    settings = {"command_tools": ["run_command"], "command_argument": "command",
                "other_commands": "allow"}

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

    def test_argument_vectors_and_other_values(self) -> None:
        self.assertEqual(self.verdict("run_command", command=["rm", "-rf", "/"]), DENY)
        self.assertEqual(self.verdict("run_command", command=["git", "status"]), ALLOW)
        self.assertEqual(self.verdict("run_command", command=["rm", "-rf", "dir with space"]),
                         REQUIRE_APPROVAL)
        for value in (42, None, [1, 2], {"cmd": "ls"}):
            with self.subTest(value=value):
                self.assertEqual(self.verdict("run_command", command=value), DENY)
        self.assertEqual(self.verdict("run_command"), DENY)


class DestructiveCommandsDefaultTest(_ExampleCase):
    policy = "destructive_commands.py"
    tools = ("run_command",)
    settings: dict[str, Any] = {}

    def test_every_other_command_needs_approval_by_default(self) -> None:
        self.assertEqual(self.verdict("run_command", command="ls"), REQUIRE_APPROVAL)
        self.assertEqual(self.verdict("run_command", command="rm -rf /"), DENY)

    def test_a_command_tool_that_is_not_exposed_stops_the_guard(self) -> None:
        with self.assertRaises(StartupError) as caught:
            self.make_guard({"command_tools": ["shell"]})
        self.assertIn("tool 'shell', which no upstream server exposes", str(caught.exception))


class OutboundDataTest(_ExampleCase):
    policy = "outbound_data.py"
    tools = ("fetch",)
    settings = {"network_tools": ["fetch"], "allowed_hosts": ["docs.python.org"]}

    def test_hosts(self) -> None:
        cases = [
            ("https://docs.python.org/3/library/", ALLOW),
            ("HTTPS://DOCS.python.org./x?q=1#top", ALLOW),
            ("https://docs.python.org:443/x", ALLOW),
            ("https://evil.example/?data=secret", DENY),
            ("https://docs.python.org.evil.example/", DENY),
            ("https://sub.docs.python.org/", DENY),             # no subdomains
            ("https://user:pw@docs.python.org/", DENY),
            ("https://docs.python.org@evil.example/", DENY),
            ("https://evil.example\\@docs.python.org/", DENY),  # parsers disagree
            ("https://evil.example\\.docs.python.org/", DENY),
            ("https://docs.python.org\t.evil.example/", DENY),
            ("https://docs.python.org /", DENY),
            ("https://dоcs.python.org/", DENY),                 # Cyrillic о
            ("https:docs.python.org", DENY),
            ("ftp://docs.python.org/", DENY),
            ("file:///etc/passwd", DENY),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                self.assertEqual(self.verdict("fetch", url=url), expected)
        self.assertEqual(self.verdict("fetch"), DENY)
        self.assertEqual(self.verdict("fetch", url=["https://docs.python.org/"]), DENY)

    def test_subdomains_when_allowed(self) -> None:
        guard = self.make_guard({**self.settings, "allow_subdomains": True})
        self.assertEqual(self.verdict("fetch", guard, url="https://sub.docs.python.org/"), ALLOW)
        self.assertEqual(self.verdict("fetch", guard, url="https://xdocs.python.org/"), DENY)


class SuspendAfterDenialsTest(_ExampleCase):
    policy = "suspend_after_denials.py"
    tools = ("any",)
    settings = {"max_denials": 2}

    def test_suspension(self) -> None:
        # No rule allows anything here: each call is denied by default, and
        # the third one by the suspension rule.
        self.assertEqual((self.verdict("any"), self.verdict("any")), (DENY, DENY))
        outcome = self.guard.begin(ToolCall("any", "up", "any", {}))
        self.assertEqual(outcome.record["reasons"][0]["rule_id"], "suspended_session")
        self.assertEqual(self.guard.context_store.get_latest("default").values["denials"], 3)

    def test_every_refusal_counts(self) -> None:
        self.guard.refuse(ToolCall("nope", "", "nope", {}), "guard", "not exposed")
        self.verdict("any")
        self.assertTrue(self.guard.context_store.get_latest("default").values["suspended"])

    def test_invalid_setting(self) -> None:
        for value in (0, "5", 1.5, True):
            with self.subTest(value=value):
                with self.assertRaises(StartupError):
                    self.make_guard({"max_denials": value})


class ExampleConfigurationTest(unittest.TestCase):
    def test_the_example_configuration_is_valid(self) -> None:
        config = load_config(EXAMPLES / "guard.toml")
        self.assertEqual(config.policy_path, (EXAMPLES / "policies" / "workdir_writes.py").resolve())
        self.assertTrue(config.policy_path.is_file())
        self.assertTrue(config.audit_fsync)


if __name__ == "__main__":
    unittest.main()

"""The examples run as documented: four domains, a shell script, a Node.js
program, and a sinmonto-mcp policy tested with the command."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest

from _support import EXAMPLES, PACKAGE, REPO_ROOT, PathShim, run


def effects(stdout: str) -> list[list[str]]:
    return [[e["effect_type"] for e in json.loads(line)["effects"]]
            for line in stdout.splitlines()]


class DomainExamplesTest(unittest.TestCase):
    def batch(self, policy: str, events: str, *extra: str) -> list[list[str]]:
        done = run("eval", str(EXAMPLES / "policies" / policy),
                   str(EXAMPLES / "events" / events), "--batch", *extra)
        self.assertEqual(done.returncode, 0, done.stderr)
        return effects(done.stdout)

    def test_iot(self) -> None:
        done = run("eval", str(EXAMPLES / "policies" / "iot_overheat.py"),
                   str(EXAMPLES / "events" / "reading.json"))
        self.assertEqual(effects(done.stdout.replace("\n", "") + "\n"), [["ALERT"]])

    def test_security(self) -> None:
        self.assertEqual(self.batch("login_attempts.py", "logins.jsonl"),
                         [[], [], [], ["LOCK_ACCOUNT"]])

    def test_payment(self) -> None:
        self.assertEqual(self.batch("payment_review.py", "payments.jsonl", "--decimal"),
                         [["APPROVE"], ["REVIEW"], ["REFUSE"], ["REFUSE"]])

    def test_ai_agent(self) -> None:
        self.assertEqual(self.batch("agent_tools.py", "agent_calls.jsonl"),
                         [["ALLOW"], ["ALLOW"], ["DENY"], ["REQUIRE_APPROVAL"]])


class ShellExampleTest(unittest.TestCase):
    @unittest.skipIf(shutil.which("bash") is None, "bash is not available")
    def test_ci_gate_script(self) -> None:
        shim = PathShim()
        self.addCleanup(shim.cleanup)
        script = str(EXAMPLES / "shell" / "ci_gate.sh")
        denied = subprocess.run(["bash", script], capture_output=True, text=True,
                                env=shim.env(), cwd=PACKAGE, timeout=120)
        self.assertEqual(denied.returncode, 1, denied.stderr)
        self.assertIn("gate: at least one call is denied", denied.stdout)
        self.assertIn("[match]    writes_in_workspace", denied.stdout)
        passed = subprocess.run(
            ["bash", script, "examples/policies/login_attempts.py", "examples/events/logins.jsonl"],
            capture_output=True, text=True, env=shim.env(), cwd=PACKAGE, timeout=120)
        self.assertEqual(passed.returncode, 0, passed.stderr)
        self.assertIn("gate: passed", passed.stdout)


class NodeExampleTest(unittest.TestCase):
    def test_node_stream(self) -> None:
        node = shutil.which("node")
        if node is None:
            if os.environ.get("SINMONTO_REQUIRE_NODE") == "1":
                self.fail("node is required (SINMONTO_REQUIRE_NODE=1) but not found")
            self.skipTest("node is not available")
        shim = PathShim()
        self.addCleanup(shim.cleanup)
        done = subprocess.run([node, "examples/node/stream.mjs"], capture_output=True,
                              text=True, env=shim.env(), cwd=PACKAGE, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines(), [
            "sensor-12 v1: no effect",
            "sensor-12 v2: ALERT",
            "sensor-12 v3: ALERT",
            "sensor-12 v4: ALERT, MAINTENANCE",
        ])


class McpPolicyTest(unittest.TestCase):
    """A sinmonto-mcp policy, tested with sinmonto eval (same convention)."""

    def test_guard_policy_with_tool_call_events(self) -> None:
        try:
            import sinmonto_mcp  # noqa: F401
        except ImportError:
            self.skipTest("sinmonto-mcp is not installed")
        policy = REPO_ROOT / "packages" / "sinmonto-mcp" / "examples" / "policies" / \
            "workdir_writes.py"
        if not policy.is_file():
            self.skipTest("sinmonto-mcp examples are not in this checkout")

        def call(tool: str, **arguments: str) -> str:
            payload = {"tool": tool, "upstream": "filesystem", "upstream_tool": tool,
                       "arguments": arguments, "session": "ci", "client": None,
                       **{f"arg.{k}": v for k, v in arguments.items()}}
            return json.dumps({"entity_id": "ci", "fact": {"type": "mcp.tool_call",
                                                           "payload": payload}})
        settings = PACKAGE / "tests" / "_workdir_settings.json"
        settings.write_text('{"workdir": "/srv/project"}')
        self.addCleanup(settings.unlink)
        lines = [call("write_file", path="/srv/project/notes.md"),
                 call("write_file", path="/etc/passwd"),
                 call("read_file", path="/anywhere")]
        done = run("eval", str(policy), "--batch", "--settings", str(settings),
                   "--fail-on", "DENY", input="\n".join(lines) + "\n")
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(effects(done.stdout), [["ALLOW"], ["DENY"], ["ALLOW"]])


if __name__ == "__main__":
    unittest.main()

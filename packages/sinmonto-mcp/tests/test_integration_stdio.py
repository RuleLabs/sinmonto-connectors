"""Integration tests: a real MCP exchange over stdio.

A scripted client (the official SDK's ``Client``) starts the guard as a
subprocess; the guard starts a fake upstream server, also over stdio. Both
protocol eras are exercised: the initialize handshake (2025-11-25, approval
through ``elicitation/create``) and 2026-07-28 (approval through
``input_required``).
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from typing import Any

import anyio
import mcp_types as types

from _support import Workspace, child_env, guard_client

MODES = ("legacy", "2026-07-28")


def _text(result: types.CallToolResult) -> str:
    return result.content[0].text


async def approve(ctx: Any, params: Any) -> types.ElicitResult:
    return types.ElicitResult(action="accept", content={"approve": True})


async def refuse(ctx: Any, params: Any) -> types.ElicitResult:
    return types.ElicitResult(action="accept", content={"approve": False})


async def decline(ctx: Any, params: Any) -> types.ElicitResult:
    return types.ElicitResult(action="decline")


async def cancel(ctx: Any, params: Any) -> types.ElicitResult:
    return types.ElicitResult(action="cancel")


async def too_slow(ctx: Any, params: Any) -> types.ElicitResult:
    await anyio.sleep(3)
    return types.ElicitResult(action="accept", content={"approve": True})


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)

    def calls(self, config: Any, calls: list[tuple[str, dict]], mode: str = "legacy",
              elicitation: Any = None) -> list[types.CallToolResult]:
        async def run() -> list[types.CallToolResult]:
            async with guard_client(config, mode, elicitation) as client:
                return [await client.call_tool(name, args) for name, args in calls]
        return anyio.run(run)


class ForwardAndDenyTest(_Case):
    def test_tools_are_listed_with_upstream_descriptions(self) -> None:
        config = self.ws.write_config()

        async def run() -> list[types.Tool]:
            async with guard_client(config) as client:
                return (await client.list_tools()).tools
        tools = anyio.run(run)
        self.assertEqual([t.name for t in tools][:3], ["read_file", "write_file", "run_command"])
        self.assertEqual(tools[0].description, "Read a file.")

    def test_allowed_call_is_forwarded(self) -> None:
        config = self.ws.write_config()
        for mode in MODES:
            with self.subTest(mode=mode):
                (result,) = self.calls(config, [("read_file", {"path": "/etc/hosts"})], mode)
                self.assertFalse(result.is_error)
                self.assertEqual(_text(result), 'upstream ran read_file with {"path": "/etc/hosts"}')
        self.assertEqual(len(self.ws.upstream_calls()), 2)

    def test_denied_call_is_explained_and_never_forwarded(self) -> None:
        config = self.ws.write_config()
        for mode in MODES:
            with self.subTest(mode=mode):
                (result,) = self.calls(config, [("write_file", {"path": "/etc/passwd"})], mode)
                self.assertTrue(result.is_error)
                self.assertEqual(_text(result), (
                    "sinmonto-mcp denied the call to tool 'write_file':\n"
                    "- write_inside_workdir: writing outside /work is not allowed "
                    "(condition: tool eq 'write_file')"))
        self.assertEqual(self.ws.upstream_calls(), [])

    def test_unknown_tool_is_denied(self) -> None:
        config = self.ws.write_config()
        (result,) = self.calls(config, [("not_a_tool", {})])
        self.assertTrue(result.is_error)
        self.assertIn("not exposed by any configured upstream", _text(result))
        self.assertEqual(self.ws.audit_records()[-1]["source"], "guard")

    def test_upstream_failure_is_reported(self) -> None:
        config = self.ws.write_config()
        (result,) = self.calls(config, [("explode", {})])
        self.assertTrue(result.is_error)
        self.assertEqual(len(self.ws.upstream_calls()), 1)  # it did reach the upstream


class FailClosedTest(_Case):
    def test_rule_error_denies(self) -> None:
        config = self.ws.write_config()
        (result,) = self.calls(config, [("crash", {})])
        self.assertTrue(result.is_error)
        self.assertIn("the policy evaluation failed, so the guard fails closed", _text(result))
        self.assertIn("crashing_rule", _text(result))
        record = self.ws.audit_records()[-1]
        self.assertEqual((record["verdict"], record["source"]), ("DENY", "error"))
        self.assertEqual(self.ws.upstream_calls(), [])

    def test_default_verdict_is_deny(self) -> None:
        config = self.ws.write_config()
        (result,) = self.calls(config, [("unlisted", {})])
        self.assertTrue(result.is_error)
        self.assertIn("no policy rule decided, and the default verdict is DENY", _text(result))
        self.assertEqual(self.ws.audit_records()[-1]["source"], "default")

    def test_default_verdict_can_be_allow(self) -> None:
        config = self.ws.write_config(default_verdict="allow")
        (result,) = self.calls(config, [("unlisted", {})])
        self.assertFalse(result.is_error)
        self.assertEqual(self.ws.audit_records()[-1]["source"], "default")

    def test_unwritable_audit_log_denies(self) -> None:
        blocker = self.ws.dir / "not_a_dir"
        blocker.write_text("file")
        config = self.ws.write_config(audit=blocker / "audit.jsonl")
        (result,) = self.calls(config, [("read_file", {"path": "/x"})])
        self.assertTrue(result.is_error)
        self.assertIn("the audit log cannot be written", _text(result))
        self.assertEqual(self.ws.upstream_calls(), [])


class ApprovalTest(_Case):
    def test_approved_call_is_forwarded(self) -> None:
        config = self.ws.write_config()
        for mode in MODES:
            with self.subTest(mode=mode):
                (result,) = self.calls(config, [("run_command", {"command": "ls"})], mode,
                                       elicitation=approve)
                self.assertFalse(result.is_error, _text(result))
                approval = self.ws.audit_records()[-1]["approval"]
                self.assertEqual(approval["approved"], True)
                self.assertEqual(approval["mechanism"], {
                    "legacy": "elicitation/create", "2026-07-28": "input_required"}[mode])
                events = [r["event"] for r in self.ws.audit_records()]
                if mode == "2026-07-28":
                    self.assertEqual(events[-2:], ["approval_requested", "decision"])
                else:
                    self.assertNotIn("approval_requested", events)
        self.assertEqual(len(self.ws.upstream_calls()), 2)

    def test_refused_declined_cancelled(self) -> None:
        config = self.ws.write_config(settings={"workdir": "/work", "max_denials": 100})
        cases = [(refuse, "the user did not approve"), (decline, "the user declined"),
                 (cancel, "the user cancelled")]
        for mode in MODES:
            for callback, detail in cases:
                with self.subTest(mode=mode, answer=callback.__name__):
                    (result,) = self.calls(config, [("run_command", {"command": "rm x"})],
                                           mode, elicitation=callback)
                    self.assertTrue(result.is_error)
                    self.assertIn("a human approval is required", _text(result))
                    self.assertIn(f"Not approved: {detail}.", _text(result))
        self.assertEqual(self.ws.upstream_calls(), [])

    def test_client_without_elicitation_is_refused_with_the_reason(self) -> None:
        config = self.ws.write_config()
        for mode in MODES:
            with self.subTest(mode=mode):
                (result,) = self.calls(config, [("run_command", {"command": "ls"})], mode)
                self.assertTrue(result.is_error)
                self.assertIn("this client does not support MCP elicitation", _text(result))
        self.assertEqual(self.ws.upstream_calls(), [])

    def test_approval_timeout(self) -> None:
        config = self.ws.write_config(timeout=1)
        for mode in MODES:
            with self.subTest(mode=mode):
                (result,) = self.calls(config, [("run_command", {"command": "ls"})], mode,
                                       elicitation=too_slow)
                self.assertTrue(result.is_error)
                self.assertTrue("no answer within 1 seconds" in _text(result)
                                or "unknown, already used or expired" in _text(result),
                                _text(result))
        self.assertEqual(self.ws.upstream_calls(), [])

    def test_forged_request_state_is_refused(self) -> None:
        config = self.ws.write_config()

        async def run() -> types.CallToolResult:
            async with guard_client(config, "2026-07-28", approve) as client:
                return await client.session.call_tool(
                    "run_command", {"command": "ls"}, request_state="forged",
                    input_responses={"sinmonto_approval": types.ElicitResult(
                        action="accept", content={"approve": True})})
        result = anyio.run(run)
        self.assertTrue(result.is_error)
        self.assertIn("unknown, already used or expired", _text(result))
        self.assertEqual(self.ws.upstream_calls(), [])


class AuditAndStateTest(_Case):
    def test_audit_record_with_redacted_arguments(self) -> None:
        config = self.ws.write_config()
        self.calls(config, [("run_command", {"command": "echo SECRET-123"})],
                   elicitation=approve)
        text = self.ws.audit.read_text()
        self.assertNotIn("SECRET-123", text)
        record = self.ws.audit_records()[-1]
        self.assertEqual(record["arguments"], {"command": "<redacted>"})
        self.assertEqual(record["verdict"], "ALLOW")
        self.assertEqual(record["policy_verdict"], "REQUIRE_APPROVAL")
        trees = {rt["rule_id"]: rt["condition_tree"]
                 for rt in record["decision"]["trace"]["rule_traces"]}
        self.assertEqual(trees["commands_need_approval"]["actual_value"], "<redacted>")
        self.assertEqual(trees["read_only"]["actual_value"], "run_command")  # not an argument
        self.assertEqual(record["verdict_event"]["has_errors"], False)

    def test_audit_without_redaction(self) -> None:
        config = self.ws.write_config(redact=False)
        self.calls(config, [("run_command", {"command": "echo visible"})], elicitation=approve)
        record = self.ws.audit_records()[-1]
        self.assertEqual(record["arguments"], {"command": "echo visible"})
        trees = {rt["rule_id"]: rt["condition_tree"]
                 for rt in record["decision"]["trace"]["rule_traces"]}
        self.assertEqual(trees["commands_need_approval"]["actual_value"], "echo visible")

    def test_every_decision_is_audited(self) -> None:
        config = self.ws.write_config()
        self.calls(config, [("read_file", {"path": "/a"}), ("write_file", {"path": "/b"}),
                            ("unlisted", {})])
        records = [r for r in self.ws.audit_records() if r["event"] == "decision"]
        self.assertEqual([(r["tool"], r["verdict"], r["source"]) for r in records], [
            ("read_file", "ALLOW", "rule"), ("write_file", "DENY", "rule"),
            ("unlisted", "DENY", "default")])
        self.assertTrue(all(r["decision"]["trace"]["rule_traces"] for r in records))

    def test_state_is_kept_between_calls(self) -> None:
        config = self.ws.write_config(settings={"workdir": "/work", "max_denials": 2})
        results = self.calls(config, [("write_file", {"path": "/x"}), ("unlisted", {}),
                                      ("read_file", {"path": "/ok"})])
        self.assertTrue(results[2].is_error)
        self.assertIn("suspended", _text(results[2]))

    def test_sqlite_state_survives_a_restart(self) -> None:
        try:
            import sinmonto_sqlite  # noqa: F401
        except ImportError:
            self.skipTest("sinmonto-sqlite is not installed")
        config = self.ws.write_config(
            settings={"workdir": "/work", "max_denials": 2},
            state={"backend": "sqlite", "path": "state.db"})
        first = self.calls(config, [("read_file", {"path": "/ok"}),
                                    ("write_file", {"path": "/x"}), ("unlisted", {})])
        self.assertFalse(first[0].is_error)
        (after_restart,) = self.calls(config, [("read_file", {"path": "/ok"})])
        self.assertTrue(after_restart.is_error)
        self.assertIn("suspended", _text(after_restart))
        self.assertTrue((self.ws.dir / "state.db").exists())

    def test_memory_state_does_not_survive_a_restart(self) -> None:
        config = self.ws.write_config(settings={"workdir": "/work", "max_denials": 2})
        self.calls(config, [("write_file", {"path": "/x"}), ("unlisted", {})])
        (after_restart,) = self.calls(config, [("read_file", {"path": "/ok"})])
        self.assertFalse(after_restart.is_error)


class StartupTest(_Case):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "sinmonto_mcp", *args],
                              capture_output=True, text=True, env=child_env(), timeout=120)

    def test_broken_policy_refuses_to_start_and_is_audited(self) -> None:
        policy = self.ws.write_policy("def register(engine, settings):\n    raise ValueError('x')\n")
        config = self.ws.write_config(policy=policy)
        done = self.run_cli("--config", str(config))
        self.assertEqual(done.returncode, 1)
        self.assertIn("cannot start", done.stderr)
        record = self.ws.audit_records()[-1]
        self.assertEqual(record["event"], "startup_failed")
        self.assertIn("register()/compile()", record["error"])

    def test_missing_policy_and_syntax_error(self) -> None:
        for policy in (self.ws.dir / "missing.py", self.ws.write_policy("def register(:\n")):
            with self.subTest(policy=policy.name):
                config = self.ws.write_config(policy=policy)
                done = self.run_cli("--config", str(config))
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertEqual(self.ws.audit_records()[-1]["event"], "startup_failed")

    def test_invalid_configuration(self) -> None:
        self.ws.config.write_text("[policy]\npath = 'p.py'\ntypo = 1\n")
        done = self.run_cli("--config", str(self.ws.config))
        self.assertEqual(done.returncode, 2)
        self.assertIn("unknown key(s) typo", done.stderr)

    def test_tool_name_collision_refuses_to_start(self) -> None:
        config = self.ws.write_config(upstreams=[{"name": "a"}, {"name": "b"}])
        done = self.run_cli("--config", str(config), "--check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("set a distinct `prefix`", done.stderr)

    def test_prefix_and_check(self) -> None:
        config = self.ws.write_config(upstreams=[
            {"name": "a"}, {"name": "b", "prefix": "b_", "env": {"FAKE_UPSTREAM_TOOLS": "read_file"}}])
        done = self.run_cli("--config", str(config), "--check")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("b_read_file  (server 'b', tool 'read_file')", done.stderr)
        self.assertIn("7 tool(s) exposed", done.stderr)

    def test_prefixed_tool_is_forwarded_under_its_upstream_name(self) -> None:
        policy = self.ws.write_policy("""
            from sinmonto import Field, rule
            from sinmonto_mcp import allow
            def register(engine, settings):
                @rule(name="b_reads", condition=Field("upstream_tool") == "read_file",
                      engine=engine)
                def reads(ctx, fact):
                    return allow("b_reads", "")
        """)
        config = self.ws.write_config(policy=policy, upstreams=[
            {"name": "b", "prefix": "b_", "env": {"FAKE_UPSTREAM_TOOLS": "read_file"}}])
        (result,) = self.calls(config, [("b_read_file", {"path": "/p"})])
        self.assertFalse(result.is_error)
        self.assertEqual(self.ws.upstream_calls(), [{"tool": "read_file",
                                                     "arguments": {"path": "/p"}}])


if __name__ == "__main__":
    unittest.main()

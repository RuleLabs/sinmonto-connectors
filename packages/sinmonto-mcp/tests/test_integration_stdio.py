"""Integration tests: a real MCP exchange over stdio.

A scripted client (the official SDK's ``Client``) starts the guard as a
subprocess; the guard starts a fake upstream server, also over stdio. Both
protocol eras are exercised: the initialize handshake (2025-11-25, approval
through ``elicitation/create``) and 2026-07-28 (approval through
``input_required``).
"""

from __future__ import annotations

import inspect
import json
import subprocess
import sys
import unittest
from typing import Any

import anyio
import mcp_types as types

from _support import Workspace, child_env, guard_client

from sinmonto_mcp._audit import verify_chain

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


def _supports_raw_input_required() -> bool:
    from mcp.client.session import ClientSession

    return "allow_input_required" in inspect.signature(ClientSession.call_tool).parameters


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

    def decisions(self) -> list[dict]:
        return [r for r in self.ws.audit_records() if r["event"] == "decision"]


class ForwardAndDenyTest(_Case):
    def test_tools_are_listed_with_the_schemas_the_guard_enforces(self) -> None:
        config = self.ws.write_config()

        async def run() -> list[types.Tool]:
            async with guard_client(config) as client:
                return (await client.list_tools()).tools
        tools = {t.name: t for t in anyio.run(run)}
        self.assertEqual(list(tools)[:3], ["read_file", "write_file", "run_command"])
        self.assertEqual(tools["read_file"].description, "Read a file.")
        self.assertEqual(tools["read_file"].input_schema, {
            "type": "object", "properties": {"path": {"type": "string"}},
            "required": ["path"], "additionalProperties": False})
        self.assertIs(tools["unlisted"].input_schema["additionalProperties"], True)

    def test_allowed_call_is_forwarded(self) -> None:
        config = self.ws.write_config()
        for mode in MODES:
            with self.subTest(mode=mode):
                (result,) = self.calls(config, [("read_file", {"path": "/etc/hosts"})], mode)
                self.assertFalse(result.is_error)
                self.assertEqual(_text(result),
                                 'upstream ran read_file with {"path": "/etc/hosts"}')
        self.assertEqual(len(self.ws.upstream_calls()), 2)

    def test_denied_call_is_explained_and_never_forwarded(self) -> None:
        config = self.ws.write_config()
        for mode in MODES:
            with self.subTest(mode=mode):
                (result,) = self.calls(
                    config, [("write_file", {"path": "/etc/passwd", "content": "x"})], mode)
                self.assertTrue(result.is_error)
                self.assertEqual(_text(result), (
                    "sinmonto-mcp denied the call to tool 'write_file':\n"
                    "- write_outside_workdir: writing outside /work is not allowed"))
                (result,) = self.calls(config, [("pay", {"amount": 5000})], mode)
                self.assertEqual(_text(result), (
                    "sinmonto-mcp denied the call to tool 'pay':\n"
                    "- big_payment: payments above 1000 are refused "
                    "(condition: arg.amount gt 1000)"))
        self.assertEqual(self.ws.upstream_calls(), [])

    def test_arguments_that_break_the_schema_are_refused(self) -> None:
        config = self.ws.write_config(settings={"workdir": "/work", "max_denials": 100})
        cases = [
            (("pay", {"amount": "5000"}), "argument 'amount' of tool 'pay': expected number"),
            (("pay", {"amount": 5, "to": "x"}), "argument 'to' is not declared"),
            (("pay", {}), "argument 'amount' of tool 'pay' is required"),
            (("pay", {"amount": 5, "currency": "GBP"}), "must be one of"),
        ]
        results = self.calls(config, [c for c, _ in cases])
        for result, (_, fragment) in zip(results, cases):
            self.assertTrue(result.is_error)
            self.assertIn(fragment, _text(result))
        self.assertEqual([r["source"] for r in self.decisions()], ["schema"] * 4)
        self.assertEqual(self.ws.upstream_calls(), [])

    def test_oversized_arguments_are_refused(self) -> None:
        config = self.ws.write_config(default_verdict="allow",
                                      limits={"max_argument_bytes": 1000})
        (result,) = self.calls(config, [("unlisted", {"blob": "x" * 2000})])
        self.assertTrue(result.is_error)
        self.assertIn("limit max_argument_bytes", _text(result))
        record = self.decisions()[-1]
        self.assertEqual((record["source"], record["arguments"]), ("limit", None))
        self.assertEqual(self.ws.upstream_calls(), [])

    def test_unknown_tool_is_denied(self) -> None:
        config = self.ws.write_config()
        (result,) = self.calls(config, [("not_a_tool", {})])
        self.assertTrue(result.is_error)
        self.assertIn("not exposed by any configured upstream", _text(result))
        self.assertEqual(self.decisions()[-1]["source"], "guard")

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
        self.assertIn("crashing_rule: RuntimeError", _text(result))
        self.assertNotIn("bug in the policy", _text(result))
        record = self.decisions()[-1]
        self.assertEqual((record["verdict"], record["source"]), ("DENY", "error"))
        self.assertEqual(self.ws.upstream_calls(), [])

    def test_default_verdict_is_deny(self) -> None:
        config = self.ws.write_config()
        (result,) = self.calls(config, [("unlisted", {})])
        self.assertTrue(result.is_error)
        self.assertIn("no policy rule decided, and the default verdict is DENY", _text(result))
        self.assertEqual(self.decisions()[-1]["source"], "default")

    def test_default_verdict_can_be_allow(self) -> None:
        config = self.ws.write_config(default_verdict="allow")
        (result,) = self.calls(config, [("unlisted", {})])
        self.assertFalse(result.is_error)
        self.assertEqual(self.decisions()[-1]["source"], "default")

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
                record = self.decisions()[-1]
                self.assertEqual((record["verdict"], record["source"]), ("ALLOW", "approval"))
                self.assertEqual(record["approval"]["approved"], True)
                self.assertEqual(record["approval"]["mechanism"], {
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

    @unittest.skipUnless(_supports_raw_input_required(), "SDK without allow_input_required")
    def test_an_approval_binds_the_exact_call_and_is_used_once(self) -> None:
        config = self.ws.write_config(settings={"workdir": "/work", "max_denials": 100})
        yes = {"sinmonto_approval": types.ElicitResult(action="accept",
                                                       content={"approve": True})}

        async def run() -> list[Any]:
            async with guard_client(config, "2026-07-28", approve) as client:
                session = client.session
                asked = await session.call_tool("run_command", {"command": "ls"},
                                                allow_input_required=True)
                swapped = await session.call_tool(
                    "run_command", {"command": "rm -rf /"}, request_state=asked.request_state,
                    input_responses=yes)
                again = await session.call_tool(
                    "run_command", {"command": "ls"}, request_state=asked.request_state,
                    input_responses=yes)
                return [asked, swapped, again]
        asked, swapped, again = anyio.run(run)
        self.assertIsInstance(asked, types.InputRequiredResult)
        self.assertIn("does not match the call that required approval", _text(swapped))
        self.assertIn("unknown, already used or expired", _text(again))
        self.assertEqual(self.ws.upstream_calls(), [])
        # the original call is concluded too: one final line per call
        self.assertEqual([(r["verdict"], r["approval"] and r["approval"]["action"])
                          for r in self.decisions()],
                         [("DENY", "mismatch"), ("DENY", None), ("DENY", None)])

    @unittest.skipUnless(_supports_raw_input_required(), "SDK without allow_input_required")
    def test_a_pending_approval_is_concluded_when_the_guard_stops(self) -> None:
        config = self.ws.write_config()

        async def run() -> Any:
            async with guard_client(config, "2026-07-28", approve) as client:
                return await client.session.call_tool("run_command", {"command": "ls"},
                                                      allow_input_required=True)
        self.assertIsInstance(anyio.run(run), types.InputRequiredResult)
        record = self.decisions()[-1]
        self.assertEqual((record["verdict"], record["approval"]["action"]),
                         ("DENY", "abandoned"))
        self.assertEqual(self.ws.upstream_calls(), [])


class AuditAndStateTest(_Case):
    def test_audit_record_with_redacted_arguments(self) -> None:
        config = self.ws.write_config()
        self.calls(config, [("pay", {"amount": 5000, "note": "SECRET-123"})])
        text = self.ws.audit.read_text()
        self.assertNotIn("SECRET-123", text)
        record = self.decisions()[-1]
        self.assertEqual(record["arguments"], {"amount": "<redacted>", "note": "<redacted>"})
        self.assertEqual(record["verdict"], "DENY")
        trees = {rt["rule_id"]: rt["condition_tree"]
                 for rt in record["decision"]["trace"]["rule_traces"]}
        self.assertEqual(trees["big_payment"]["actual_value"], "<redacted>")
        self.assertEqual(record["verdict_event"]["has_errors"], False)

    def test_audit_without_redaction(self) -> None:
        config = self.ws.write_config(redact=False)
        self.calls(config, [("pay", {"amount": 5000, "note": "visible"})])
        record = self.decisions()[-1]
        self.assertEqual(record["arguments"], {"amount": 5000, "note": "visible"})
        trees = {rt["rule_id"]: rt["condition_tree"]
                 for rt in record["decision"]["trace"]["rule_traces"]}
        self.assertEqual(trees["big_payment"]["actual_value"], 5000)

    def test_every_decision_is_audited_and_chained(self) -> None:
        config = self.ws.write_config()
        self.calls(config, [("read_file", {"path": "/a"}),
                            ("write_file", {"path": "/b", "content": ""}),
                            ("unlisted", {})])
        self.assertEqual([(r["tool"], r["verdict"], r["source"]) for r in self.decisions()], [
            ("read_file", "ALLOW", "rule"), ("write_file", "DENY", "rule"),
            ("unlisted", "DENY", "default")])
        self.assertTrue(all(r["decision"]["trace"]["rule_traces"] for r in self.decisions()))
        self.assertEqual(verify_chain(self.ws.audit).problems, ())

    def test_state_is_kept_between_calls(self) -> None:
        config = self.ws.write_config(settings={"workdir": "/work", "max_denials": 2})
        results = self.calls(config, [("write_file", {"path": "/x", "content": ""}),
                                      ("unlisted", {}), ("read_file", {"path": "/ok"})])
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
                                    ("write_file", {"path": "/x", "content": ""}),
                                    ("unlisted", {})])
        self.assertFalse(first[0].is_error)
        (after_restart,) = self.calls(config, [("read_file", {"path": "/ok"})])
        self.assertTrue(after_restart.is_error)
        self.assertIn("suspended", _text(after_restart))
        self.assertTrue((self.ws.dir / "state.db").exists())

    def test_memory_state_does_not_survive_a_restart(self) -> None:
        config = self.ws.write_config(settings={"workdir": "/work", "max_denials": 2})
        self.calls(config, [("write_file", {"path": "/x", "content": ""}), ("unlisted", {})])
        (after_restart,) = self.calls(config, [("read_file", {"path": "/ok"})])
        self.assertFalse(after_restart.is_error)

    def test_the_guard_rotates_its_audit_log(self) -> None:
        config = self.ws.write_config()
        config.write_text(config.read_text().replace("[approval]", "max_records = 2\n[approval]"))
        self.calls(config, [("read_file", {"path": f"/f{i}"}) for i in range(5)])
        archive = self.ws.audit.with_name("audit.jsonl.1")
        self.assertEqual(len(archive.read_text().splitlines()), 2)
        self.assertEqual(len(self.ws.audit.read_text().splitlines()), 1)
        self.assertEqual(len(self.ws.upstream_calls()), 5)
        self.assertEqual(verify_chain(self.ws.audit).problems, ())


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

    def test_a_rule_scoped_to_a_missing_tool_refuses_to_start(self) -> None:
        policy = self.ws.write_policy("""
            from sinmonto_mcp import calls, deny_rule
            def register(engine, settings):
                @deny_rule(on=calls("delete_file"), engine=engine)
                def no_delete(ctx, fact):
                    return "never"
        """)
        done = self.run_cli("--config", str(self.ws.write_config(policy=policy)), "--check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("rule 'no_delete' is scoped to tool 'delete_file', which no upstream "
                      "server exposes", done.stderr)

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
        policy = self.ws.write_policy("""
            from sinmonto import Field
            from sinmonto_mcp import calls, deny_rule
            def register(engine, settings):
                @deny_rule(on=calls("pay"), condition=Field("arg.note") == "x", engine=engine)
                def note(ctx, fact):
                    return "no"
        """)
        config = self.ws.write_config(policy=policy, upstreams=[
            {"name": "a"},
            {"name": "b", "prefix": "b_", "env": {"FAKE_UPSTREAM_TOOLS": "read_file"}}])
        done = self.run_cli("--config", str(config), "--check")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("b_read_file  (server 'b', tool 'read_file')", done.stderr)
        self.assertIn("8 tool(s) exposed", done.stderr)
        self.assertIn("rules that can be UNKNOWN", done.stderr)
        self.assertIn("  note\n", done.stderr)

    def test_prefixed_tool_is_forwarded_under_its_upstream_name(self) -> None:
        policy = self.ws.write_policy("""
            from sinmonto import Field
            from sinmonto_mcp import TOOL_CALL, allow_rule
            def register(engine, settings):
                @allow_rule(on_signal=TOOL_CALL, condition=Field("upstream_tool") == "read_file",
                            engine=engine)
                def b_reads(ctx, fact):
                    return ""
        """)
        config = self.ws.write_config(policy=policy, upstreams=[
            {"name": "b", "prefix": "b_", "env": {"FAKE_UPSTREAM_TOOLS": "read_file"}}])
        (result,) = self.calls(config, [("b_read_file", {"path": "/p"})])
        self.assertFalse(result.is_error, _text(result))
        self.assertEqual(self.ws.upstream_calls(), [{"tool": "read_file",
                                                     "arguments": {"path": "/p"}}])

    def test_verify_audit_command(self) -> None:
        config = self.ws.write_config()
        self.calls(config, [("read_file", {"path": "/a"}), ("read_file", {"path": "/b"})])
        done = self.run_cli("verify-audit", str(self.ws.audit))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("lines: 2", done.stdout)
        lines = self.ws.audit.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        # someone changes the verdict of the first call, after the fact
        self.ws.audit.write_text(lines[0].replace('"verdict":"ALLOW"', '"verdict":"DENY"', 1)
                                 + "\n" + lines[1] + "\n")
        done = self.run_cli("verify-audit", str(self.ws.audit))
        self.assertEqual(done.returncode, 1)
        self.assertIn("audit.jsonl line 2: prev does not match the previous line", done.stdout)


if __name__ == "__main__":
    unittest.main()

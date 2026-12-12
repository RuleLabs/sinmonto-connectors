"""The MCP side of the guard: upstream connections, the stdio server and the
approval flow (MCP elicitation)."""

from __future__ import annotations

import hashlib
import json
import secrets
import sys
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

import anyio
import anyio.to_thread
import mcp_types as types
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from ._config import UpstreamConfig
from ._guard import Approval, Evaluation, Guard, Outcome, Pending, StartupError, ToolCall
from ._schema import ToolSpec, tool_spec
from ._verdicts import ALLOW, describe

APPROVAL_KEY = "sinmonto_approval"
APPROVAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "approve": {
            "type": "boolean",
            "title": "Approve this tool call",
            "description": "true to run the call once, false to refuse it",
        }
    },
    "required": ["approve"],
}
_MAX_SHOWN_ARGUMENTS = 4000


@dataclass
class UpstreamTool:
    upstream: str
    name: str            # name on the upstream server
    tool: types.Tool     # as exposed to the client (prefixed name, enforced schema)
    client: Client
    spec: ToolSpec


@dataclass
class _Pending:
    pending: Pending
    digest: str
    expires: float


def _digest(call: ToolCall) -> str:
    """Fingerprint of a call (tool and arguments). A call that cannot be
    encoded (too deep, an integer too long for text) gets a fresh random
    value, which matches no pending approval."""
    try:
        text = json.dumps([call.tool, call.arguments], sort_keys=True, default=repr,
                          ensure_ascii=True)
    except (ValueError, TypeError, RecursionError):
        return "unencodable:" + secrets.token_hex(16)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


async def connect_upstreams(configs: tuple[UpstreamConfig, ...], stack: AsyncExitStack,
                            client_info: types.Implementation) -> dict[str, UpstreamTool]:
    """Start every upstream server, list its tools, build the tool registry.

    The guard's client side declares no sampling, elicitation or roots
    capability: requests of that kind from an upstream server are not relayed
    to the user's client.
    """
    registry: dict[str, UpstreamTool] = {}
    for cfg in configs:
        params = StdioServerParameters(command=cfg.command, args=list(cfg.args),
                                       env=dict(cfg.env) or None, cwd=cfg.cwd)
        client = Client(params, mode="auto", cache=None, client_info=client_info)
        try:
            await stack.enter_async_context(client)
            tools: list[types.Tool] = []
            cursor = None
            while True:
                page = await client.list_tools(cursor=cursor)
                tools.extend(page.tools)
                cursor = page.next_cursor
                if not cursor:
                    break
        except Exception as exc:
            raise StartupError(
                f"upstream server {cfg.name!r} ({cfg.command}) failed to start or to "
                f"list its tools: {type(exc).__name__}: {exc}"
            ) from exc
        for tool in tools:
            exposed = cfg.prefix + tool.name
            if exposed in registry:
                raise StartupError(
                    f"tool name {exposed!r} is exposed by both {registry[exposed].upstream!r} "
                    f"and {cfg.name!r}: set a distinct `prefix` on one of these upstreams"
                )
            try:
                spec = tool_spec(exposed, cfg.name, tool.name, tool.input_schema)
            except Exception as exc:
                raise StartupError(
                    f"upstream server {cfg.name!r}: tool {tool.name!r} cannot be exposed: "
                    f"{type(exc).__name__}: {exc}") from exc
            registry[exposed] = UpstreamTool(
                upstream=cfg.name, name=tool.name,
                tool=tool.model_copy(update={"name": exposed,
                                             "input_schema": dict(spec.input_schema)}),
                client=client, spec=spec,
            )
    return registry


def _client_name(ctx: Any) -> str | None:
    params = getattr(ctx.session, "client_params", None)
    info = getattr(params, "client_info", None)
    name = getattr(info, "name", None)
    return name if isinstance(name, str) else None


def _supports_form_elicitation(ctx: Any) -> bool:
    caps = ctx.session.client_capabilities
    elicitation = getattr(caps, "elicitation", None) if caps is not None else None
    if elicitation is None:
        return False
    # An empty elicitation capability means form mode (MCP 2025-11-25).
    return elicitation.form is not None or elicitation.url is None


def _error_result(message: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=message)],
                                is_error=True)


def approval_from(result: Any, mechanism: str) -> Approval:
    """Read an elicitation result: approved only on ``accept`` with
    ``approve`` exactly ``true``."""
    action = getattr(result, "action", None)
    content = getattr(result, "content", None) or {}
    if action == "accept":
        if isinstance(content, dict) and content.get("approve") is True:
            return Approval(mechanism, True, "accept", True, "approved by the user")
        return Approval(mechanism, True, "accept", False, "the user did not approve")
    if action == "decline":
        return Approval(mechanism, True, "decline", False, "the user declined")
    if action == "cancel":
        return Approval(mechanism, True, "cancel", False, "the user cancelled")
    return Approval(mechanism, True, "invalid", False, "invalid answer from the client")


class GuardServer:
    """The MCP server the client talks to."""

    def __init__(self, guard: Guard, registry: dict[str, UpstreamTool]) -> None:
        self.guard = guard
        self.registry = registry
        self.timeout = guard.config.approval_timeout
        self._pending: dict[str, _Pending] = {}
        from . import __version__

        self.server = Server(
            "sinmonto-mcp",
            version=__version__,
            on_list_tools=self._list_tools,
            on_call_tool=self._call_tool,
        )

    async def run_stdio(self) -> None:
        try:
            async with stdio_server() as (read_stream, write_stream):
                await self.server.run(read_stream, write_stream,
                                      self.server.create_initialization_options())
        finally:
            with anyio.CancelScope(shield=True):
                await self.abandon_pending("the guard stopped before an answer")

    async def abandon_pending(self, detail: str) -> None:
        """Conclude every approval still waiting (``input_required``) as not
        approved: each call gets its final decision line."""
        waiting = list(self._pending.values())
        self._pending.clear()
        for entry in waiting:
            await self._conclude_quietly(entry.pending, Approval(
                "input_required", True, "abandoned", False, detail))

    async def _list_tools(self, ctx: Any, params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[entry.tool for entry in self.registry.values()])

    def _approval_message(self, evaluation: Evaluation) -> str:
        call = evaluation.call
        try:
            shown = json.dumps(dict(call.arguments), ensure_ascii=False, default=repr,
                               indent=2)
        except Exception:
            shown = repr(dict(call.arguments))
        if len(shown) > _MAX_SHOWN_ARGUMENTS:
            shown = shown[:_MAX_SHOWN_ARGUMENTS] + "\n... (truncated)"
        lines = [
            f"sinmonto-mcp: the tool '{call.tool}' (server '{call.upstream}') needs your "
            "approval.",
            "Policy reasons:",
            *describe(evaluation.resolution.reasons),
            "Arguments sent by the agent (untrusted):",
            shown,
        ]
        return "\n".join(lines)

    async def _call_tool(self, ctx: Any, params: types.CallToolRequestParams) -> Any:
        await self._expire_pending()
        arguments = dict(params.arguments or {})
        entry = self.registry.get(params.name)
        client = _client_name(ctx)
        if entry is None:
            call = ToolCall(params.name, "", params.name, arguments, client)
            outcome = await anyio.to_thread.run_sync(
                self.guard.refuse, call, "guard",
                "this tool is not exposed by any configured upstream server")
            return _error_result(outcome.message)
        call = ToolCall(params.name, entry.upstream, entry.name, arguments, client)
        modern = ctx.protocol_version in MODERN_PROTOCOL_VERSIONS
        if modern and params.request_state is not None:
            return await self._resume(params, call, entry)
        result = await anyio.to_thread.run_sync(self.guard.begin, call,
                                                _supports_form_elicitation(ctx))
        if isinstance(result, Outcome):
            return await self._after(result, entry, call)
        if modern:
            return await self._ask_input_required(result)
        approval = await self._elicit(ctx, result.evaluation)
        outcome = await anyio.to_thread.run_sync(self.guard.conclude, result, approval)
        return await self._after(outcome, entry, call)

    async def _after(self, outcome: Outcome, entry: UpstreamTool, call: ToolCall) -> Any:
        if outcome.verdict != ALLOW:
            return _error_result(outcome.message)
        return await self._forward(entry, call)

    async def _elicit(self, ctx: Any, evaluation: Evaluation) -> Approval:
        """Handshake-era clients: a server-to-client ``elicitation/create``.
        The session lock is not held while the human answers."""
        mechanism = "elicitation/create"
        try:
            with anyio.fail_after(self.timeout):
                result = await ctx.session.elicit_form(
                    self._approval_message(evaluation), APPROVAL_SCHEMA,
                    related_request_id=ctx.request_id)
        except TimeoutError:
            return Approval(mechanism, True, "timeout", False,
                            f"no answer within {self.timeout:g} seconds")
        except Exception as exc:
            return Approval(mechanism, True, "error", False,
                            f"the elicitation failed ({type(exc).__name__})")
        return approval_from(result, mechanism)

    async def _ask_input_required(self, pending: Pending) -> Any:
        """2026-07-28 clients: return ``input_required``; the client retries
        the call with the answer. The request state is a random token: the
        pending decision stays here, bound to the tool and its arguments, used
        once, and expires after the approval timeout."""
        evaluation = pending.evaluation
        token = secrets.token_urlsafe(32)
        self._pending[token] = _Pending(pending, _digest(evaluation.call),
                                        time.monotonic() + self.timeout)
        try:
            await anyio.to_thread.run_sync(self.guard.record_approval_requested,
                                           evaluation, "input_required")
        except (OSError, ValueError) as exc:
            del self._pending[token]
            sys.stderr.write(f"sinmonto-mcp: cannot write the audit log: {exc}\n")
            approval = Approval("input_required", False, "error", False,
                                "the audit log cannot be written")
            outcome = await anyio.to_thread.run_sync(self.guard.conclude, pending, approval)
            return _error_result(outcome.message)
        return types.InputRequiredResult(
            input_requests={APPROVAL_KEY: types.ElicitRequest(
                params=types.ElicitRequestFormParams(
                    message=self._approval_message(evaluation),
                    requested_schema=APPROVAL_SCHEMA,
                ))},
            request_state=token,
        )

    async def _resume(self, params: types.CallToolRequestParams, call: ToolCall,
                      entry: UpstreamTool) -> Any:
        waiting = self._pending.pop(params.request_state, None)
        if waiting is None:
            outcome = await anyio.to_thread.run_sync(
                self.guard.refuse, call, "approval",
                "the approval request is unknown, already used or expired")
            return _error_result(outcome.message)
        if waiting.digest != _digest(call):
            detail = "the retried call does not match the call that required approval"
            await anyio.to_thread.run_sync(
                self.guard.conclude, waiting.pending,
                Approval("input_required", True, "mismatch", False, detail))
            outcome = await anyio.to_thread.run_sync(self.guard.refuse, call, "approval",
                                                     detail)
            return _error_result(outcome.message)
        answer = (params.input_responses or {}).get(APPROVAL_KEY)
        approval = approval_from(answer, "input_required") if answer is not None else \
            Approval("input_required", True, "missing", False, "the client sent no answer")
        outcome = await anyio.to_thread.run_sync(self.guard.conclude, waiting.pending,
                                                 approval)
        return await self._after(outcome, entry, call)

    async def _expire_pending(self) -> None:
        now = time.monotonic()
        expired = [self._pending.pop(t) for t, p in list(self._pending.items())
                   if p.expires < now]
        for waiting in expired:
            await self._conclude_quietly(waiting.pending, Approval(
                "input_required", True, "timeout", False,
                f"no answer within {self.timeout:g} seconds"))

    async def _conclude_quietly(self, pending: Pending, approval: Approval) -> None:
        try:
            await anyio.to_thread.run_sync(self.guard.conclude, pending, approval)
        except Exception as exc:  # the guard keeps serving
            sys.stderr.write(f"sinmonto-mcp: {type(exc).__name__}: {exc}\n")

    async def _forward(self, entry: UpstreamTool, call: ToolCall) -> Any:
        try:
            return await entry.client.call_tool(entry.name, dict(call.arguments))
        except Exception as exc:
            sys.stderr.write(
                f"sinmonto-mcp: upstream {entry.upstream!r} failed on {entry.name!r}: "
                f"{type(exc).__name__}: {exc}\n")
            return _error_result(
                f"sinmonto-mcp allowed the call, but the upstream server "
                f"'{entry.upstream}' failed: {type(exc).__name__}: {exc}")


__all__ = ["GuardServer", "connect_upstreams", "approval_from", "UpstreamTool"]

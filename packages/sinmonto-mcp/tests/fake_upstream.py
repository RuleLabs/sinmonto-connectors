"""A fake upstream MCP server (stdio) for the integration tests.

Each call it receives is appended to the JSON Lines file named by the
FAKE_UPSTREAM_LOG environment variable, so the tests can check that a denied
call never reached it. FAKE_UPSTREAM_TOOLS (comma-separated) limits the tools
it exposes.
"""

from __future__ import annotations

import json
import os

import anyio
import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

_PATH = {"type": "string"}

#: name -> (description, input schema)
TOOLS: dict[str, tuple[str, dict]] = {
    "read_file": ("Read a file.", {
        "type": "object", "properties": {"path": _PATH}, "required": ["path"]}),
    "write_file": ("Write a file.", {
        "type": "object",
        "properties": {"path": _PATH, "content": {"type": "string"}},
        "required": ["path", "content"]}),
    "run_command": ("Run a shell command.", {
        "type": "object", "properties": {"command": {"type": "string"}},
        "required": ["command"]}),
    "pay": ("Send a payment.", {
        "type": "object",
        "properties": {"amount": {"type": "number"},
                       "currency": {"enum": ["EUR", "USD"]},
                       "note": {"type": "string"}},
        "required": ["amount"]}),
    "explode": ("Always fails.", {"type": "object", "properties": {}}),
    "crash": ("A tool whose policy rule raises.", {"type": "object", "properties": {}}),
    "unlisted": ("A tool no policy rule mentions; any argument.", {
        "type": "object", "additionalProperties": True}),
}


def _tools() -> list[str]:
    wanted = os.environ.get("FAKE_UPSTREAM_TOOLS")
    return [t for t in TOOLS if not wanted or t in wanted.split(",")]


async def list_tools(ctx, params):  # noqa: ANN001
    return types.ListToolsResult(tools=[
        types.Tool(name=name, description=TOOLS[name][0], input_schema=TOOLS[name][1])
        for name in _tools()
    ])


async def call_tool(ctx, params):  # noqa: ANN001
    log = os.environ.get("FAKE_UPSTREAM_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"tool": params.name, "arguments": params.arguments}) + "\n")
    if params.name == "explode":
        raise RuntimeError("upstream exploded")
    return types.CallToolResult(content=[types.TextContent(
        type="text", text=f"upstream ran {params.name} with {json.dumps(params.arguments)}")])


server = Server("fake-upstream", on_list_tools=list_tools, on_call_tool=call_tool)


async def main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    anyio.run(main)

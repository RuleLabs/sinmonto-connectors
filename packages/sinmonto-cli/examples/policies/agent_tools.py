"""Example policy (AI agents): decide on the tool calls of an agent.

Facts describe a tool call: {"tool": "...", "path": "...", "command": "..."}.
Writes must stay inside a workspace; shell commands need a human.

Settings (optional): {"workspace": "/workspace"}
"""

import posixpath

from sinmonto import Effect, FactSchema, Field, rule

FACT_SCHEMAS = [
    FactSchema("tool_call", required={"tool": "text"},
               optional={"path": "text", "command": "text"}),
]


def register(engine, settings):
    workspace = settings.get("workspace", "/workspace").rstrip("/")

    @rule(name="read_tools", priority=10, condition=Field("tool").in_(("read_file", "search")),
          on="tool_call", emits=("ALLOW",), writes=(), derives=False, engine=engine)
    def read_tools(ctx, fact):
        return Effect("ALLOW", {"reason": "read-only tool"}, "read_tools")

    @rule(name="writes_in_workspace", priority=50, condition=Field("tool") == "write_file",
          on="tool_call", emits=("ALLOW", "DENY"), writes=(), derives=False, engine=engine)
    def writes_in_workspace(ctx, fact):
        path = posixpath.normpath(str(fact.payload.get("path", "")))
        if path == workspace or path.startswith(workspace + "/"):
            return Effect("ALLOW", {"reason": "inside the workspace"}, "writes_in_workspace")
        return Effect("DENY", {"reason": f"write outside {workspace}"}, "writes_in_workspace")

    @rule(name="shell_needs_human", priority=50, condition=Field("tool") == "run_command",
          on="tool_call", emits=("REQUIRE_APPROVAL",), writes=(), derives=False,
          engine=engine)
    def shell_needs_human(ctx, fact):
        return Effect("REQUIRE_APPROVAL", {"reason": "shell command"}, "shell_needs_human")

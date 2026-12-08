"""Example policy: destructive shell commands.

For an MCP server that runs commands. Some patterns are always refused,
others need a human approval. Pattern matching is a heuristic safety net,
not a sandbox: a command can be disguised (a script, an encoding, an alias).
For stronger control, set ``other_commands = "require_approval"`` so that
every command not explicitly safe needs an approval.

Configuration:

    [policy]
    path = "destructive_commands.py"

    [policy.settings]
    command_tools = ["run_command"]      # tools that run a command
    command_argument = "command"          # argument holding the command line
    other_commands = "allow"              # or "require_approval"
"""

import re

from sinmonto import Field, rule

from sinmonto_mcp import allow, deny, require_approval

ALWAYS_DENY = (
    (r"\brm\s+(-\w+\s+)*-\w*[rR]\w*\s+(-\w+\s+)*(/|~|\$HOME)/?(\s|$)", "recursive delete of / or home"),
    (r"\bmkfs(\.\w+)?\b", "formats a file system"),
    (r"\bdd\b.*\bof=/dev/", "writes to a raw device"),
    (r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:", "fork bomb"),
)
NEED_APPROVAL = (
    (r"\brm\s+(-\w+\s+)*-\w*[rRf]", "forced or recursive delete"),
    (r"\bgit\s+push\b.*(--force\b|--force-with-lease\b|\s-f\b)", "force push"),
    (r"\bgit\s+reset\s+--hard\b", "discards local changes"),
    (r"\bgit\s+clean\s+-\w*f", "deletes untracked files"),
    (r"\b(DROP|TRUNCATE)\s+(TABLE|DATABASE|SCHEMA)\b", "drops data"),
    (r"\bkubectl\s+delete\b", "deletes cluster resources"),
    (r"\bterraform\s+destroy\b", "destroys infrastructure"),
    (r"\b(shutdown|reboot|halt|poweroff)\b", "stops the machine"),
    (r"\bchmod\s+(-\w+\s+)*-R\b|\bchown\s+(-\w+\s+)*-R\b", "recursive permission change"),
)


def register(engine, settings):
    tools = tuple(settings.get("command_tools", ["run_command"]))
    argument = settings.get("command_argument", "command")
    other = settings.get("other_commands", "allow")
    if other not in ("allow", "require_approval"):
        raise ValueError("other_commands must be 'allow' or 'require_approval'")

    @rule(name="destructive_commands", priority=100, condition=Field("tool").in_(tools),
          engine=engine)
    def destructive_commands(ctx, fact):
        command = str(fact.payload["arguments"].get(argument, ""))
        for pattern, why in ALWAYS_DENY:
            if re.search(pattern, command, re.IGNORECASE):
                return deny("destructive_commands", f"refused: {why}")
        for pattern, why in NEED_APPROVAL:
            if re.search(pattern, command, re.IGNORECASE):
                return require_approval("destructive_commands", why)
        if other == "require_approval":
            return require_approval("destructive_commands", "every command needs approval")
        return allow("destructive_commands", "no destructive pattern found")

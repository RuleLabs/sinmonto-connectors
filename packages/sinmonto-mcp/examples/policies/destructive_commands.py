"""Example policy: destructive shell commands.

For an MCP server that runs commands. Some patterns are always refused,
others need a human approval, and every other command needs an approval too
unless ``other_commands = "allow"``.

Pattern matching is a heuristic safety net, not a sandbox: a command can be
disguised (a script, an encoding, an alias, a variable). That is why the
default for the commands no pattern recognizes is ``require_approval``:
with ``other_commands = "allow"``, a disguised destructive command runs.

The command argument may be a string, or a list of strings (an argument
vector, joined with shell quoting before the patterns are tried). Any other
value, or a missing argument, is refused.

Configuration:

    [policy]
    path = "destructive_commands.py"

    [policy.settings]
    command_tools = ["run_command"]      # tools that run a command
    command_argument = "command"          # argument holding the command line
    other_commands = "require_approval"   # default; or "allow"
"""

import re
import shlex

from sinmonto import rule

from sinmonto_mcp import (
    ALLOW,
    DENY,
    REQUIRE_APPROVAL,
    allow,
    calls,
    deny,
    require_approval,
)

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


def command_text(value):
    """The command line, or None if the argument is neither a string nor a
    list of strings."""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value):
        return shlex.join(value)
    return None


def register(engine, settings):
    tools = settings.get("command_tools", ["run_command"])
    argument = settings.get("command_argument", "command")
    other = settings.get("other_commands", "require_approval")
    if other not in ("allow", "require_approval"):
        raise ValueError("other_commands must be 'allow' or 'require_approval'")

    @rule(name="destructive_commands", priority=100, on=calls(tools),
          emits=(ALLOW, DENY, REQUIRE_APPROVAL), writes=(), derives=False, engine=engine)
    def destructive_commands(ctx, fact):
        arguments = fact.payload["arguments"]
        if argument not in arguments:
            return deny("destructive_commands", f"no {argument!r} argument")
        command = command_text(arguments[argument])
        if command is None:
            return deny("destructive_commands",
                        f"the {argument!r} argument is neither a string nor a list of strings")
        for pattern, why in ALWAYS_DENY:
            if re.search(pattern, command, re.IGNORECASE):
                return deny("destructive_commands", f"refused: {why}")
        for pattern, why in NEED_APPROVAL:
            if re.search(pattern, command, re.IGNORECASE):
                return require_approval("destructive_commands", why)
        if other == "require_approval":
            return require_approval("destructive_commands",
                                    "no known pattern: every other command needs approval")
        return allow("destructive_commands", "no destructive pattern found")

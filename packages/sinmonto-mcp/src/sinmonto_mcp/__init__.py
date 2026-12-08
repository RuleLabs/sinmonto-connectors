"""sinmonto-mcp: a guard for the tool calls of AI agents over MCP.

The guard sits between an MCP client and upstream MCP servers. Every
``tools/call`` becomes a sinmonto ``Fact`` and ``Signal``; the user's policy
(sinmonto rules written in Python) returns ``ALLOW``, ``DENY`` or
``REQUIRE_APPROVAL`` effects, and the guard executes the verdict. The rule
decides, the guard executes.

Names for policy files:

- ``allow``, ``deny``, ``require_approval``: build verdict effects;
- ``ALLOW``, ``DENY``, ``REQUIRE_APPROVAL``: the effect types;
- ``TOOL_CALL``, ``VERDICT``: the fact types the guard submits.
"""

from ._verdicts import (
    ALLOW,
    DENY,
    REQUIRE_APPROVAL,
    TOOL_CALL,
    VERDICT,
    allow,
    deny,
    require_approval,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "ALLOW",
    "DENY",
    "REQUIRE_APPROVAL",
    "TOOL_CALL",
    "VERDICT",
    "allow",
    "deny",
    "require_approval",
]

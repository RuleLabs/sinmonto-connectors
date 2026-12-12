"""sinmonto-mcp: a guard for the tool calls of AI agents over MCP.

The guard sits between an MCP client and upstream MCP servers. Every
``tools/call`` becomes a sinmonto ``Fact`` and ``Signal``; the user's policy
(sinmonto rules written in Python) returns ``ALLOW``, ``DENY`` or
``REQUIRE_APPROVAL`` effects, and the guard executes the verdict. The rule
decides, the guard executes.

Names for policy files:

- ``allow_rule``, ``deny_rule``, ``approval_rule``: rule decorators that
  declare their verdict;
- ``allow``, ``deny``, ``require_approval``: build verdict effects;
- ``calls``: the fact types of the calls to some tools, for ``on=``;
- ``exposed_tools``: the names of the tools the guard exposes;
- ``ALLOW``, ``DENY``, ``REQUIRE_APPROVAL``: the effect types;
- ``TOOL_CALL`` (signal type of every tool call) and ``VERDICT`` (fact and
  signal type of the verdict event).
"""

from ._verdicts import (
    ALLOW,
    DENY,
    REQUIRE_APPROVAL,
    TOOL_CALL,
    VERDICT,
    allow,
    allow_rule,
    approval_rule,
    calls,
    deny,
    deny_rule,
    exposed_tools,
    require_approval,
)

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "ALLOW",
    "DENY",
    "REQUIRE_APPROVAL",
    "TOOL_CALL",
    "VERDICT",
    "allow",
    "allow_rule",
    "approval_rule",
    "calls",
    "deny",
    "deny_rule",
    "exposed_tools",
    "require_approval",
]

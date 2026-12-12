"""Example policy: suspend a session after repeated denials.

Shows the per-session state. After each decision, the guard submits the
final verdict to the policy: a fact and a signal of type ``VERDICT``
(``"mcp.verdict"``), with the fields ``verdict`` (ALLOW or DENY),
``source`` (rule, default, error, unknown, schema, limit, guard or
approval), ``called_tool``, ``called_upstream`` and ``call_id``. Every
refusal reaches it, whatever its cause; filter on ``source`` to count only
some of them.

A rule counts the denials in the session context; once suspended, every
call is refused. With ``[state] backend = "sqlite"`` the suspension survives
a restart of the guard; delete the state file (or use a new
``[session] entity_id``) to lift it.

This file only suspends: combine it with rules that allow what you need
(copy them into the same ``register`` function).

Configuration:

    [policy]
    path = "suspend_after_denials.py"

    [policy.settings]
    max_denials = 5
"""

from sinmonto import Field, rule

from sinmonto_mcp import DENY, TOOL_CALL, VERDICT, deny_rule


def register(engine, settings):
    max_denials = settings.get("max_denials", 5)
    if type(max_denials) is not int or max_denials < 1:
        raise ValueError("max_denials must be an integer >= 1")

    # every tool call, whatever the tool: the rule reads no field
    @deny_rule(priority=1000, on_signal=TOOL_CALL, engine=engine)
    def suspended_session(ctx, fact):
        if ctx.get("suspended", False):
            return f"session suspended after {ctx.get('denials', 0)} denials"
        return None

    # every verdict event: the fields of VERDICT facts only
    @rule(name="count_denials", on=VERDICT, condition=Field("verdict") == DENY,
          emits=(), writes=("denials", "suspended"), derives=False, engine=engine)
    def count_denials(ctx, fact):
        denials = ctx.get("denials", 0) + 1
        return {"denials": denials, "suspended": denials >= max_denials}

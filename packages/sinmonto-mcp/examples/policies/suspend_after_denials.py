"""Example policy: suspend a session after repeated denials.

Shows the per-session state. After each decision the guard submits the final
verdict to the policy (fact type ``mcp.verdict``, with the fields
``verdict``, ``source``, ``called_tool`` and ``called_upstream``). A rule
counts the denials in the session context; once suspended, every call is
refused. With ``[state] backend = "sqlite"`` the suspension survives a
restart of the guard; delete the state file (or use a new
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

from sinmonto_mcp import deny


def register(engine, settings):
    max_denials = int(settings.get("max_denials", 5))

    # Field("tool") exists in tool-call facts only, Field("verdict") in
    # verdict facts only: each rule sees the event it is written for.
    @rule(name="suspended_session", priority=1000, condition=Field("tool") != "",
          engine=engine)
    def suspended_session(ctx, fact):
        if ctx.get("suspended", False):
            return deny("suspended_session",
                        f"session suspended after {ctx.get('denials', 0)} denials")
        return None

    @rule(name="count_denials", condition=Field("verdict") == "DENY", engine=engine)
    def count_denials(ctx, fact):
        denials = ctx.get("denials", 0) + 1
        return {"denials": denials, "suspended": denials >= max_denials}

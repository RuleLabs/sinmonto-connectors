"""Policy used by the integration tests."""

from sinmonto import Field, rule

from sinmonto_mcp import (
    DENY,
    TOOL_CALL,
    VERDICT,
    allow_rule,
    approval_rule,
    calls,
    deny_rule,
)


def register(engine, settings):
    workdir = settings.get("workdir", "/work")
    max_denials = settings.get("max_denials", 3)

    @deny_rule(priority=1000, on_signal=TOOL_CALL, engine=engine)
    def suspended(ctx, fact):
        if ctx.get("suspended"):
            return "the session is suspended after repeated denials"
        return None

    @allow_rule(on=calls("read_file"), engine=engine)
    def read_only(ctx, fact):
        return "read-only tool"

    @deny_rule(on=calls("write_file"), engine=engine)
    def write_outside_workdir(ctx, fact):
        if not fact.payload["arg.path"].startswith(workdir + "/"):
            return f"writing outside {workdir} is not allowed"
        return None

    @allow_rule(on=calls("write_file"), engine=engine)
    def write_inside_workdir(ctx, fact):
        if fact.payload["arg.path"].startswith(workdir + "/"):
            return f"inside {workdir}"
        return None

    @approval_rule(on=calls("run_command"), engine=engine)
    def commands_need_approval(ctx, fact):
        return "shell commands need a human"

    @deny_rule(on=calls("pay"), condition=Field("arg.amount") > 1000, engine=engine)
    def big_payment(ctx, fact):
        return "payments above 1000 are refused"

    @allow_rule(on=calls("pay"), condition=Field("arg.amount") <= 1000, engine=engine)
    def small_payment(ctx, fact):
        return "small payment"

    @allow_rule(on=calls("explode"), engine=engine)
    def explode_is_allowed(ctx, fact):
        return "to test upstream failures"

    @allow_rule(on=calls("crash"), engine=engine)
    def crashing_rule(ctx, fact):
        raise RuntimeError("bug in the policy")

    @rule(name="count_denials", on=VERDICT, condition=Field("verdict") == DENY,
          emits=(), writes=("denials", "suspended"), engine=engine)
    def count_denials(ctx, fact):
        denials = ctx.get("denials", 0) + 1
        return {"denials": denials, "suspended": denials >= max_denials}

    @rule(name="count_allowed", on=VERDICT, condition=Field("verdict") == "ALLOW",
          emits=(), writes=("allowed",), engine=engine)
    def count_allowed(ctx, fact):
        return {"allowed": ctx.get("allowed", 0) + 1}

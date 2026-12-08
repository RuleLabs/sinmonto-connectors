"""Policy used by the integration tests."""

from sinmonto import Field, rule

from sinmonto_mcp import allow, deny, require_approval


def register(engine, settings):
    workdir = settings.get("workdir", "/work")
    max_denials = settings.get("max_denials", 3)

    @rule(name="suspended", priority=1000, condition=Field("tool") != "", engine=engine)
    def suspended(ctx, fact):
        if ctx.get("suspended"):
            return deny("suspended", "the session is suspended after repeated denials")
        return None

    @rule(name="read_only", priority=10, condition=Field("tool") == "read_file", engine=engine)
    def read_only(ctx, fact):
        return allow("read_only", "read-only tool")

    @rule(name="write_inside_workdir", priority=100,
          condition=Field("tool") == "write_file", engine=engine)
    def write_inside(ctx, fact):
        path = str(fact.payload["arguments"].get("path", ""))
        if path.startswith(workdir + "/"):
            return allow("write_inside_workdir", f"inside {workdir}")
        return deny("write_inside_workdir", f"writing outside {workdir} is not allowed")

    @rule(name="commands_need_approval", priority=50,
          condition=Field("arg.command") != "", engine=engine)
    def commands(ctx, fact):
        return require_approval("commands_need_approval", "shell commands need a human")

    @rule(name="explode_is_allowed", condition=Field("tool") == "explode", engine=engine)
    def explode(ctx, fact):
        return allow("explode_is_allowed", "to test upstream failures")

    @rule(name="crashing_rule", condition=Field("tool") == "crash", engine=engine)
    def crashing(ctx, fact):
        raise RuntimeError("bug in the policy")

    @rule(name="count_denials", condition=Field("verdict") == "DENY", engine=engine)
    def count_denials(ctx, fact):
        denials = ctx.get("denials", 0) + 1
        return {"denials": denials, "suspended": denials >= max_denials}

    @rule(name="count_allowed", condition=Field("verdict") == "ALLOW", engine=engine)
    def count_allowed(ctx, fact):
        return {"allowed": ctx.get("allowed", 0) + 1}

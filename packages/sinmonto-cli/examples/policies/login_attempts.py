"""Example policy (security): lock an account after repeated failed logins.

Failed attempts are counted in the account's context; a success resets the
count. At the third failure in a row, a LOCK_ACCOUNT effect is produced.

Settings (optional): {"max_failures": 3}
"""

from sinmonto import Effect, FactSchema, Field, rule

FACT_SCHEMAS = [FactSchema("login", required={"success": "bool"}, optional={"ip": "text"})]


def register(engine, settings):
    max_failures = settings.get("max_failures", 3)

    @rule(name="failed_login", priority=10, condition=Field("success") == False,
          on="login", emits=("LOCK_ACCOUNT",), writes=("failures",), derives=False,
          engine=engine)
    def failed_login(ctx, fact):
        failures = ctx.get("failures", 0) + 1
        out = [{"failures": failures}]
        if failures >= max_failures:
            out.append(Effect("LOCK_ACCOUNT", {"failures": failures,
                                               "ip": fact.payload.get("ip")},
                              "failed_login"))
        return out

    @rule(name="successful_login", condition=Field("success") == True,
          on="login", emits=(), writes=("failures",), derives=False, engine=engine)
    def successful_login(ctx, fact):
        return {"failures": 0}

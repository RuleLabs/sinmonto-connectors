"""Example policy (operations and IoT): temperature alerts per sensor.

Each reading above the threshold raises an ALERT and is counted in the
sensor's context; from the third one, a MAINTENANCE effect is added.

The schema of "reading" facts is declared: `sinmonto check` refuses a
condition that could never be true on a valid reading, and an event whose
payload does not follow it is invalid input.

Settings (optional): {"threshold": 80, "maintenance_after": 3}
"""

from sinmonto import Effect, FactSchema, Field, rule

FACT_SCHEMAS = [
    FactSchema("reading", required={"celsius": "number"}, optional={"zone": "text"}),
]


def register(engine, settings):
    threshold = settings.get("threshold", 80)
    maintenance_after = settings.get("maintenance_after", 3)

    @rule(name="overheat", priority=10, condition=Field("celsius") > threshold,
          on="reading", emits=("ALERT", "MAINTENANCE"), writes=("alerts",), derives=False,
          engine=engine)
    def overheat(ctx, fact):
        alerts = ctx.get("alerts", 0) + 1
        effects = [Effect("ALERT", {"celsius": fact.payload["celsius"], "alerts": alerts},
                          "overheat")]
        if alerts >= maintenance_after:
            effects.append(Effect("MAINTENANCE", {"alerts": alerts}, "overheat"))
        return effects + [{"alerts": alerts}]

    @rule(name="normal_reading", condition=Field("celsius") <= threshold,
          on="reading", emits=(), writes=("last_normal",), derives=False, engine=engine)
    def normal_reading(ctx, fact):
        return {"last_normal": fact.payload["celsius"]}

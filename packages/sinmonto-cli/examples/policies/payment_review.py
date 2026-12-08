"""Example policy (payment): approve, review or refuse a payment.

Amounts are compared exactly: run the command with --decimal so that a
non-integer amount such as 1000.10 is read as a Decimal.

Settings (optional): {"review_above": "1000", "refuse_above": "10000",
                      "blocked_countries": ["XX"]}
"""

from decimal import Decimal

from sinmonto import Effect, Field, rule


def register(engine, settings):
    review_above = Decimal(str(settings.get("review_above", "1000")))
    refuse_above = Decimal(str(settings.get("refuse_above", "10000")))
    blocked = tuple(settings.get("blocked_countries", ["XX"]))

    @rule(name="blocked_country", priority=100, condition=Field("country").in_(blocked),
          engine=engine)
    def blocked_country(ctx, fact):
        return Effect("REFUSE", {"reason": "blocked country"}, "blocked_country")

    @rule(name="amount_limits", priority=10, condition=Field("amount") > 0, engine=engine)
    def amount_limits(ctx, fact):
        if fact.payload.get("country") in blocked:
            return None  # already refused by blocked_country
        amount = Decimal(str(fact.payload["amount"]))
        if amount > refuse_above:
            return Effect("REFUSE", {"reason": f"amount above {refuse_above}"}, "amount_limits")
        if amount > review_above:
            return Effect("REVIEW", {"reason": f"amount above {review_above}"}, "amount_limits")
        return Effect("APPROVE", {"amount": str(amount)}, "amount_limits")

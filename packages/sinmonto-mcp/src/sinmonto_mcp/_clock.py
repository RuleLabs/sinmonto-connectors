"""The guard's clock, injected into the engine (the engine never reads time),
and exact decimal arithmetic for the guard's own computations."""

from __future__ import annotations

import decimal
import threading
import time
from decimal import Decimal


def _context(digits: int) -> decimal.Context:
    return decimal.Context(prec=max(digits, 1), Emax=decimal.MAX_EMAX, Emin=decimal.MIN_EMIN,
                           traps=[decimal.Inexact, decimal.InvalidOperation, decimal.Overflow])


def exact_sub(a: Decimal, b: Decimal) -> Decimal:
    """``a - b`` for finite Decimals, exact whatever the decimal context of the
    thread (whose precision would otherwise round the result)."""
    exponent = min(a.as_tuple().exponent, b.as_tuple().exponent)
    digits = max(a.adjusted(), b.adjusted(), exponent) - exponent + 2
    return _context(digits).subtract(a, b)


def exact_mul(a: Decimal, b: Decimal) -> Decimal:
    """``a * b`` for finite Decimals, exact whatever the decimal context."""
    digits = len(a.as_tuple().digits) + len(b.as_tuple().digits)
    return _context(digits).multiply(a, b)


#: str(Decimal) follows the decimal context of the thread (an exponent written
#: "e" when capitals is 0); decimals are written through this fixed context.
_TEXT_CONTEXT = decimal.Context(capitals=1)


def decimal_text(value: Decimal) -> str:
    """Canonical text of a Decimal, the same in every thread."""
    return _TEXT_CONTEXT.to_sci_string(value)


class GuardClock:
    """Wall-clock Unix seconds as a ``Decimal``, never going backwards.

    The value is built exactly from ``time.time_ns()`` (nine decimal places),
    whatever the decimal context of the thread. The engine raises
    ``ClockError`` when time goes back for an entity (sinmonto
    ``core-spec.md``). If the system clock is corrected, or if the guard
    restarts with a state saved at a later instant, this clock stays at the
    last instant it returned (``floor``) until the system clock catches up.
    """

    def __init__(self, floor: Decimal | None = None) -> None:
        self._last = floor if floor is not None else Decimal(0)
        self._lock = threading.Lock()

    def now(self) -> Decimal:
        current = Decimal(f"{time.time_ns()}E-9")
        with self._lock:
            if current > self._last:
                self._last = current
            return self._last

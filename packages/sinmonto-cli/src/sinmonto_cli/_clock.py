"""The command's clock, injected into the engine (the engine never reads
time itself)."""

from __future__ import annotations

import time
from decimal import Decimal


class CliClock:
    """Unix seconds as a ``Decimal``.

    - ``fixed`` given (``--now``): always that instant, for reproducible output.
    - Otherwise: the wall clock, never going backwards, and never behind a
      floor raised to the last saved context of the entity about to be
      evaluated (so a restart with a saved state does not cause a
      ``ClockError`` when the system clock was corrected).
    """

    def __init__(self, fixed: Decimal | None = None) -> None:
        self.fixed = fixed
        self._last = Decimal(0)

    def now(self) -> Decimal:
        if self.fixed is not None:
            return self.fixed
        current = Decimal(time.time_ns()) / Decimal(1_000_000_000)
        if current > self._last:
            self._last = current
        return self._last

    def raise_floor(self, instant: Decimal) -> None:
        if self.fixed is None and instant.is_finite() and instant > self._last:
            self._last = instant

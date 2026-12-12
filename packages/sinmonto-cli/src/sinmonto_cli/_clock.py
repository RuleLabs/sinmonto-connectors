"""The command's clock, injected into the engine (the engine never reads
time itself)."""

from __future__ import annotations

import time
from decimal import Decimal


class CliClock:
    """Unix seconds as an exact ``Decimal``.

    - ``fixed`` given (``--now``): always that instant, for reproducible output.
    - Otherwise: the wall clock, in nanoseconds, never going backwards, and
      never behind a floor raised to the saved context of every entity the
      engine loads (see ``_store.RecordingContextStore``), so that a state
      saved by a clock that was ahead (another machine, a corrected system
      clock) does not cause a ``ClockError``.

    The instant is built from the integer number of nanoseconds by the
    ``Decimal`` constructor, which is exact: no arithmetic, so nothing depends
    on the decimal context of the thread (which policy code can change).
    """

    def __init__(self, fixed: Decimal | None = None) -> None:
        self.fixed = fixed
        self._last = Decimal(0)

    def now(self) -> Decimal:
        if self.fixed is not None:
            return self.fixed
        current = Decimal(f"{time.time_ns()}E-9")
        if current > self._last:
            self._last = current
        return self._last

    def raise_floor(self, instant: Decimal) -> None:
        if self.fixed is None and instant.is_finite() and instant > self._last:
            self._last = instant

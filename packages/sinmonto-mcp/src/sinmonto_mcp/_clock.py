"""The guard's clock, injected into the engine (the engine never reads time)."""

from __future__ import annotations

import threading
import time
from decimal import Decimal


class GuardClock:
    """Wall-clock Unix seconds as a ``Decimal``, never going backwards.

    The engine raises ``ClockError`` when time goes back for an entity
    (sinmonto ``core-spec.md`` section 1). If the system clock is corrected,
    or if the guard restarts with a state saved at a later instant, this clock
    stays at the last instant it returned (``floor``) until the system clock
    catches up.
    """

    def __init__(self, floor: Decimal | None = None) -> None:
        self._last = floor if floor is not None else Decimal(0)
        self._lock = threading.Lock()

    def now(self) -> Decimal:
        current = Decimal(time.time_ns()) / Decimal(1_000_000_000)
        with self._lock:
            if current > self._last:
                self._last = current
            return self._last

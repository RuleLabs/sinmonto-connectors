"""The context store seen by the engine: the user's store (in memory or
SQLite), wrapped by the command."""

from __future__ import annotations

from typing import Sequence

from sinmonto import ContextStore, FrozenContext

from ._clock import CliClock


class RecordingContextStore(ContextStore):
    """Forwards to the real store, and:

    - raises the clock's floor to the timestamp of every context the engine
      loads, before the engine reads the clock for that entity: without
      ``--now``, a saved context dated in the future never causes a
      ``ClockError``, for the root entity as for the entities of a cascade;
    - keeps the contexts of the last successful ``save_all()``: the output
      shows the contexts this evaluation wrote, even if another process
      writes the same entities right after.
    """

    def __init__(self, inner: ContextStore, clock: CliClock) -> None:
        self.inner = inner
        self.clock = clock
        self.saved: tuple[FrozenContext, ...] = ()

    def get_latest(self, entity_id: str) -> FrozenContext | None:
        context = self.inner.get_latest(entity_id)
        if isinstance(context, FrozenContext):
            self.clock.raise_floor(context.timestamp)
        return context

    def save_all(self, contexts: Sequence[FrozenContext]) -> None:
        contexts = tuple(contexts)
        self.inner.save_all(contexts)
        self.saved = contexts

    def take_saved(self) -> tuple[FrozenContext, ...]:
        """The contexts saved since the last call, then forget them."""
        saved, self.saved = self.saved, ()
        return saved

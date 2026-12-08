"""Exceptions of sinmonto-sqlite."""

from __future__ import annotations

from sinmonto import BackendError


class UnsupportedValueError(BackendError, TypeError):
    """A value cannot be stored: its type is not in ``SUPPORTED_TYPES``.

    Raised by ``save()`` and ``append()`` before anything is written. The
    message names the path and the type of the value, never the value itself,
    which may be a secret. It is a ``BackendError`` (the engine passes it to
    the caller of ``evaluate()``) and a ``TypeError``.
    """

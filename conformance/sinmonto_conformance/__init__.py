"""Reusable conformance suite for sinmonto ``ContextStore`` and ``FactStore``.

Not distributed: it lives in the repository and is run against the
in-memory stores of sinmonto, the SQLite stores, and future adapters.

Usage: subclass ``ContextStoreConformance`` or ``FactStoreConformance``
together with ``unittest.TestCase``, set ``capabilities`` and implement the
factory methods. A test that needs a capability the store does not declare
is reported as *skipped* with its reason, never as passed.

Capabilities:

- ``"persistent"``: data survives reopening (``reopen_*_store``);
- ``"namespace"``: the factory accepts ``namespace=``;
- ``"rejects_unsupported"``: values of unsupported types are refused with a
  ``BackendError`` at write time (an in-memory store accepts any value);
- ``"backend_errors"``: ``make_broken_*_store`` gives a store whose backend
  fails, to check the ``BackendError`` wrapping;
- ``"max_age"``: the fact store factory accepts ``max_age=`` and ``clock=``;
- ``"thread_safe_facts"``: concurrent ``append``/``query`` from threads are
  safe and ``query`` sees a consistent state (``InMemoryFactStore`` is
  outside this guarantee, see sinmonto ``docs/production.md``);
- ``"multiprocess"``: several processes may share the store
  (``process_factory``).
"""

from ._compare import assert_typed_equal, typed_diff
from ._suite import (
    ContextStoreConformance,
    FactStoreConformance,
    rich_values,
    unsupported_values,
)

__all__ = [
    "ContextStoreConformance",
    "FactStoreConformance",
    "assert_typed_equal",
    "rich_values",
    "typed_diff",
    "unsupported_values",
]

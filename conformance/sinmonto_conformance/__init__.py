"""Reusable conformance suite for sinmonto ``ContextStore`` and ``FactStore``.

Not distributed: it lives in the repository and is run against the
in-memory stores of sinmonto, the SQLite stores, and future adapters.

Usage: subclass ``ContextStoreConformance`` or ``FactStoreConformance``
together with ``unittest.TestCase``, set ``capabilities`` and implement the
factory methods. A test that needs a capability the store does not declare
is reported as *skipped* with its reason, never as passed.

Every store must keep every value of the sinmonto value universe exactly
(``rich_values()``), keep odd identifiers exactly (``ODD_IDENTIFIERS``: a
NUL, a lone surrogate...), save the contexts of an evaluation all or nothing
(``save_all``), and give an engine the same decisions as the in-memory
stores (``cascade_engine``, ``cascade_signals``). Values outside the
universe never reach a store: the core refuses them when a ``Fact`` or a
``FrozenContext`` is built.

Capabilities:

- ``"persistent"``: data survives reopening (``reopen_*_store``);
- ``"namespace"``: the factory accepts ``namespace=``;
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
    CASCADE_ENTITIES,
    ODD_IDENTIFIERS,
    ContextStoreConformance,
    FactStoreConformance,
    cascade_engine,
    cascade_signals,
    rich_values,
)

__all__ = [
    "CASCADE_ENTITIES",
    "ODD_IDENTIFIERS",
    "ContextStoreConformance",
    "FactStoreConformance",
    "assert_typed_equal",
    "cascade_engine",
    "cascade_signals",
    "rich_values",
    "typed_diff",
]

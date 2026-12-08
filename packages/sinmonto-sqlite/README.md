# sinmonto-sqlite

*[Version française](./README.fr.md)*

Durable stores for the [sinmonto](https://github.com/RuleLabs/sinmonto)
decision engine, built on `sqlite3` from the Python standard library. No
third-party dependency.

- `SQLiteContextStore`: a `sinmonto.ContextStore` that keeps the latest
  context of each entity in a SQLite file;
- `SQLiteFactStore`: a `sinmonto.FactStore` with the semantics of
  `InMemoryFactStore`, plus an optional age limit.

Status: 0.1.0, alpha. Requires Python 3.11+ and `sinmonto>=0.1.0,<0.2`.

## Install

```bash
pip install sinmonto-sqlite
```

## Use

```python
from decimal import Decimal
from uuid import uuid4

from sinmonto import DecisionEngine, Effect, Fact, Field, ManualClock, Signal, rule
from sinmonto_sqlite import SQLiteContextStore, SQLiteFactStore

clock = ManualClock(Decimal("1767225600"))
engine = DecisionEngine(
    clock=clock,
    context_store=SQLiteContextStore("state.db"),
    fact_store=SQLiteFactStore("state.db", max_facts=50_000),
)

@rule(name="overheat", condition=Field("celsius") > 80, engine=engine)
def overheat(ctx, fact):
    alerts = ctx.get("alerts", 0) + 1
    return [Effect("ALERT", {"alerts": alerts}, "overheat"), {"alerts": alerts}]

engine.compile()
reading = Fact(uuid4(), "sensor-12", "reading", {"celsius": 91}, clock.now())
decision = engine.evaluate(Signal(uuid4(), reading, "reading", clock.now()))
```

Stop the process and start it again: the context of `sensor-12` (here
`alerts`) and its facts are read back from `state.db`.

Both stores can share one file, and the file can hold other tables of your
application (sinmonto-sqlite only creates tables prefixed with `sinmonto_`).

## What is guaranteed (and tested)

- **Atomic version check.** `save()` compares the version and writes in one
  SQLite write transaction (`BEGIN IMMEDIATE`). Between threads and between
  processes that share the file, two saves of the same version cannot both
  succeed: one wins, the other raises `StaleContextError`. Tested with
  threads and with several processes racing on the same file.
- **Type fidelity.** A context or fact read back is equal to the one written,
  types included: a `tuple` stays a `tuple`, `Decimal("1.20")` stays
  `Decimal("1.20")`, a set stays a set (the engine gives your rules a `set`
  again), a `frozenset` stays a `frozenset`, mapping order is kept.
- **No code execution on read.** Values are stored as typed JSON, never with
  `pickle`. Reading a database only runs `json.loads` and the constructors
  of the supported types.
- **Fact semantics of `InMemoryFactStore`.** Appending a known `fact_id`
  again updates the fact without a duplicate and keeps its position;
  `query()` returns facts in insertion order, `since` and `until` included,
  compared exactly as `Decimal`. Each `query()` is one SQL statement, so it
  sees a consistent state, even while other threads append.
- **Errors.** Every `sqlite3` error becomes `sinmonto.BackendError`, with
  the original error as `__cause__` (tested with a lock held by another
  connection, a file that is not a database, a corrupted row, a missing
  directory and dropped tables). `StaleContextError` is never wrapped.

The same conformance suite runs against sinmonto's in-memory stores and
against these stores; it lives in the repository (`conformance/`) and will
be reused by future adapters.

## Supported types

Inside fact payloads, context values and causality tuples: `None`, `bool`,
`int`, `float` (NaN and infinities included), `str`, `bytes`,
`decimal.Decimal`, `uuid.UUID`, `list`, `tuple`, `dict` (any mapping; keys of
any supported hashable type), `set`, `frozenset`. The list is available as
`sinmonto_sqlite.SUPPORTED_TYPES`.

Any other type is refused **when it is written**, with
`sinmonto_sqlite.UnsupportedValueError` (a `BackendError` and a `TypeError`):
`datetime`, `IntEnum`, `namedtuple`, `str` subclasses, your own classes,
integers too large to be read back. Nothing is written in that case. The
message names the path and the type, never the value.

This list is narrower than what the in-memory stores accept (they keep any
object). With the SQLite stores, a rule that puts a `datetime` in the
context makes `evaluate()` raise `UnsupportedValueError` when the context is
saved; like `StaleContextError`, it reaches the caller whatever the rule
error policy, and earlier hops of a cascade stay committed (a cascade is not
a transaction, see sinmonto's `docs/core-spec.md`). Store timestamps as
`Decimal` and enums as their value.

## Retention

| Store | Default | Options |
|---|---|---|
| `SQLiteFactStore` | at most 100,000 facts (like `InMemoryFactStore`), no age limit | `max_facts=None` for no limit; `max_age=Decimal(...)` with `clock=` |
| `SQLiteContextStore` | one row per entity (its latest context), no cap, no eviction | none |

- `max_facts`: when a new `fact_id` is appended beyond the limit, the oldest
  facts are deleted in the same transaction. The count is per namespace.
- `max_age`: in the unit of `Fact.timestamp`. A fact older than
  `clock.now() - max_age` is never returned and is deleted at the next
  `append()`. It requires a clock (time is injected, never read by the
  store).
- Contexts are not evicted: evicting one would restart the entity at version
  1 and silently reset its state. Plan the size of the file accordingly.

## Namespaces

`namespace="tenant-a"` isolates the entities and facts of several tenants in
one file: same `entity_id` or `fact_id`, separate data and versions. The
default namespace is `""`.

## Options

```python
SQLiteContextStore(path, *, namespace="", busy_timeout=5.0, journal_mode="wal")
SQLiteFactStore(path, *, namespace="", max_facts=100_000, max_age=None, clock=None,
                busy_timeout=5.0, journal_mode="wal")
```

- `busy_timeout`: seconds to wait for the write lock before `BackendError`.
- `journal_mode`: `"wal"` (default) or `"delete"`. WAL does not work on a
  network file system; keep the file on a local disk.
- Both stores have `close()` and work as context managers.

## Limits

- Only the latest context of each entity is kept, not its history.
- No encryption at rest: protect the file with file-system permissions.
- Performance has not been benchmarked; no figure is promised.
- A fact whose timestamp is `NaN` is stored but never matched by a `since`
  or `until` bound, and never expires.
- The database format is versioned (`SCHEMA_VERSION`); a file written by a
  newer version is refused, never reinterpreted.

## Project

- License: Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs and questions: GitHub issues. Code contributions are not accepted.
- Security: see [`SECURITY.md`](../../SECURITY.md).
- "sinmonto" is the name of the project; the license does not grant the use
  of the name.

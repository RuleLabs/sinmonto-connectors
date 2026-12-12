# sinmonto-sqlite

*[Version française](./README.fr.md)*

Durable stores for the [sinmonto](https://github.com/RuleLabs/sinmonto)
decision engine, built on `sqlite3` from the Python standard library. No
third-party dependency.

- `SQLiteContextStore`: a `sinmonto.ContextStore` that keeps the latest
  context of each entity in a SQLite file;
- `SQLiteFactStore`: a `sinmonto.FactStore` with the semantics of
  `InMemoryFactStore`, plus an optional age limit;
- `python -m sinmonto_sqlite verify`: checks that every row of a file can be
  read back.

Status: 0.2.0, alpha. Requires Python 3.11+ and `sinmonto>=0.2,<0.3`.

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
contexts = SQLiteContextStore("state.db")
facts = SQLiteFactStore("state.db", max_facts=50_000)
engine = DecisionEngine(clock=clock, context_store=contexts, fact_store=facts)

@rule(name="overheat", on="reading", condition=Field("celsius") > 80,
      emits=["ALERT"], engine=engine)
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

- **One evaluation is saved whole or not at all.** The engine saves the
  contexts of one evaluation, a cascade across several entities included,
  with one `save_all()`. The store checks every version and writes every
  context in one SQLite write transaction (`BEGIN IMMEDIATE`): either all
  are saved, or none is and `StaleContextError` names the entity whose
  version was taken first. Between threads, and between processes that share
  the file, two evaluations started from the same versions cannot both
  succeed. Tested with threads and with several processes racing on the same
  file.
- **Facts are a log.** As with the in-memory stores, the engine appends the
  facts of each step of a cascade before evaluating it; they are not part of
  the transaction above. A fact of an evaluation that then fails stays
  stored: the fact store records what happened, the context store what was
  decided. Evaluating the same signal again appends the same `fact_id`
  again, which updates the fact without a duplicate.
- **The whole value universe of sinmonto, read back exactly.** Any value
  that a `FrozenContext` or a `Fact` accepts is stored and read back equal,
  type included: a `tuple` stays a `tuple`, `Decimal("1.20")` keeps its
  exponent, a `datetime` keeps its UTC offset, a `date`, a `UUID` and
  `bytes` keep their type, a set stays a set (the engine gives your rules a
  `set` again), a `frozenset` stays a `frozenset`, mapping order is kept.
  Nothing the engine accepted is refused when it is saved.
- **One value, one stored text.** Values are stored in the canonical text
  of `sinmonto.codec` (format 1), and timestamps in canonical decimal text:
  the same value gives the same bytes in every process, whatever
  `PYTHONHASHSEED` and the decimal context of the thread (its precision,
  rounding or exponent letter case change nothing).
- **Identifiers kept exactly.** Entity ids, fact types and namespaces are
  compared code point by code point: no case folding, no Unicode
  normalization, no trimming of spaces; a NUL and a lone surrogate are kept.
  A text without UTF-8 form (a lone surrogate) is stored as the BLOB of its
  `surrogatepass` bytes, which never equals a text key.
- **No code execution on read.** Values are stored as JSON text, never with
  `pickle`. Reading a database only runs `json.loads` and the constructors
  of the value universe.
- **Fact semantics of `InMemoryFactStore`.** Appending a known `fact_id`
  again updates the fact without a duplicate and keeps its position;
  `query()` returns facts in insertion order, `since` and `until` included,
  compared exactly as `Decimal`. Each `query()` is one SQL statement, so it
  sees a consistent state, even while other threads append.
- **Errors.** Every `sqlite3` error becomes `sinmonto.BackendError`, with
  the original error as `__cause__` (tested with a lock held by another
  connection, a file that is not a database, a corrupted row, a missing
  directory and dropped tables). `StaleContextError` is never wrapped. A
  stored row that cannot be read back raises `BackendError`: the message
  names the row, never its values, and the row is never skipped silently, so
  a `query()` never returns a partial answer.
- **Same decisions as the in-memory stores.** The conformance suite runs a
  cascade across three entities on these stores and on the in-memory stores
  of sinmonto, then compares every decision (its trace and `trace_id`
  included), every saved context and every appended fact; the SQLite store
  is closed and reopened halfway.

The same conformance suite runs against sinmonto's in-memory stores and
against these stores; it lives in the repository (`conformance/`) and will
be reused by future adapters.

## Checking a database file

```bash
python -m sinmonto_sqlite verify state.db
```

Reads every row of the file, without writing, and prints one line per row
that cannot be read back: table, namespace, key and reason. Exit status: 0
if every row can be read, 1 if not, 2 if the file cannot be checked
(missing, not a sinmonto-sqlite database, or written by a newer version).
From Python, `sinmonto_sqlite.verify(path)` returns a tuple of
`UnreadableRow(table, namespace, key, reason)`, empty when every row can be
read.

Run it after an upgrade from 0.1 and after any change to the file made
outside the stores.

## Upgrading from 0.1

The file format does not change (`SCHEMA_VERSION` 1, values in format 1):
0.2 opens a file written by 0.1 as it is, with no migration step. A decimal
written by 0.1 with a lower-case exponent (`1e+3`, from a thread whose
decimal context had `capitals=0`) is read as `Decimal("1E+3")`.

sinmonto 0.2 refuses some values that 0.1 accepted: a `NaN` or infinite
timestamp, a `NaN` in a set or as a mapping key, an empty entity id, a
version 0, an integer of more than 2000 bits, containers nested more than
100 levels deep. A row holding one is reported by `verify`, and reading it raises
`BackendError` until it is corrected or deleted. A file is read by the
version that wrote it or a later one: 0.1 does not read the values that
only 0.2 writes (dates, datetimes, identifiers without UTF-8 form).

## Retention

| Store | Default | Options |
|---|---|---|
| `SQLiteFactStore` | at most 100,000 facts (like `InMemoryFactStore`), no age limit | `max_facts=None` for no limit; `max_age=Decimal(...)` with `clock=` |
| `SQLiteContextStore` | one row per entity (its latest context), no cap, no eviction | none |

- `max_facts`: when a new `fact_id` is appended beyond the limit, the oldest
  facts are deleted in the same transaction. The count is per namespace and
  is recomputed each time a store is opened, so rows deleted outside the
  store are taken into account.
- `max_age`: in the unit of `Fact.timestamp`. A fact older than
  `clock.now() - max_age` is never returned and is deleted at the next
  `append()`. The difference is computed exactly, whatever the precision of
  the thread's decimal context. It requires a clock (time is injected, never
  read by the store).
- Contexts are never evicted: evicting one would restart the entity at
  version 1 and silently reset its state. The `ContextStore` contract keeps
  the latest context of each entity, not its history; the history is in the
  facts.

## Versions

A context version is an integer from 1 to 2**63 - 1, the range of a SQLite
integer. Saving a higher version raises `BackendError` and writes nothing.
At one evaluation per microsecond, an entity reaches that bound after
292,000 years.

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

- `busy_timeout`: seconds to wait for the write lock before `BackendError`
  (a finite number, 0 or more).
- `journal_mode`: `"wal"` (default) or `"delete"`.
- Both stores have `close()` and work as context managers.

## The file

- A database file that a store creates is readable and writable by its
  owner only (mode `0600` on POSIX systems); SQLite gives its `-wal` and
  `-shm` files the same permissions. An existing file keeps its permissions.
- The file is not encrypted: whoever can read it reads the values.
  Encryption at rest is the job of the disk or the file system (an encrypted
  volume, for example).
- Keep the file on a local disk. The atomicity between processes rests on
  SQLite's file locks, which network file systems (NFS, SMB) do not provide
  reliably; WAL mode does not work there at all.
- Cost of each operation: `get_latest()`, and `save_all()` for each context,
  one lookup by primary key; `append()`, one write through the unique index
  of `fact_id`, plus the deletion of expired or excess facts; `get()`, one
  lookup by `fact_id`; `query()`, one pass over the facts of the entity in
  insertion order through the index `(namespace, entity_id, seq)`, the time
  bounds being checked on each of these facts.

## Project

- License: Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs and questions: GitHub issues. Code contributions are not accepted.
- Security: see [`SECURITY.md`](../../SECURITY.md).
- "sinmonto" is the name of the project; the license does not grant the use
  of the name.

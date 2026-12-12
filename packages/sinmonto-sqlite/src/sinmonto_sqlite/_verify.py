"""verify(): find the stored rows that cannot be read back."""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from sinmonto import BackendError

from ._stores import (
    SCHEMA_VERSION,
    _context_from_row,
    _fact_from_row,
    _name,
    _RowError,
)


@dataclass(frozen=True)
class UnreadableRow:
    """A stored row that this version cannot read back.

    ``table`` is ``"contexts"`` or ``"facts"``; ``key`` is the ``entity_id``
    of a context or the ``fact_id`` of a fact; ``reason`` says what is wrong,
    naming the path of a faulty value, never the value itself.
    """

    table: str
    namespace: str
    key: str
    reason: str


def _label(value: object) -> str:
    try:
        return _name(value)
    except (TypeError, ValueError):
        return repr(value)


def verify(path: str | os.PathLike[str]) -> tuple[UnreadableRow, ...]:
    """Read every context and every fact of every namespace of a database
    file, without writing anything, and return the rows that cannot be read
    back. An empty result means that the stores will read every row.

    Use it before upgrading: a file written by sinmonto-sqlite 0.1 can hold
    values that sinmonto 0.2 refuses (a timestamp that is NaN or infinite,
    an empty identifier, a NaN as a set element or a mapping key...).
    Raises ``BackendError`` if the file cannot be opened or is not a
    sinmonto-sqlite database of a version this package reads.
    """
    location = Path(path).resolve()
    if not location.is_file():
        raise BackendError(f"no database file at {os.fspath(path)!r}")
    try:
        conn = sqlite3.connect(location.as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise BackendError(f"cannot open SQLite database {os.fspath(path)!r}: {exc}") from exc
    try:
        try:
            row = conn.execute(
                "SELECT value FROM sinmonto_meta WHERE key = 'schema_version'"
            ).fetchone()
        except sqlite3.Error as exc:
            raise BackendError(
                f"{os.fspath(path)!r} is not a sinmonto-sqlite database: {exc}"
            ) from exc
        if row is None or row[0] != str(SCHEMA_VERSION):
            raise BackendError(
                f"SQLite database {os.fspath(path)!r} has sinmonto schema version "
                f"{row[0] if row else None!r}; this version of sinmonto-sqlite reads "
                f"version {SCHEMA_VERSION} only"
            )
        problems: list[UnreadableRow] = []
        try:
            for ns, entity, *rest in conn.execute(
                "SELECT namespace, entity_id, version, timestamp, causality, vals "
                "FROM sinmonto_contexts ORDER BY namespace, entity_id"
            ):
                try:
                    _context_from_row(_name(entity), tuple(rest))
                except (_RowError, TypeError, ValueError) as exc:
                    problems.append(UnreadableRow("contexts", _label(ns), _label(entity),
                                                  str(exc)))
            for ns, *rest in conn.execute(
                "SELECT namespace, fact_id, entity_id, fact_type, timestamp, causality, "
                "payload FROM sinmonto_facts ORDER BY seq"
            ):
                try:
                    _fact_from_row(tuple(rest))
                except _RowError as exc:
                    problems.append(UnreadableRow("facts", _label(ns), _label(rest[0]),
                                                  str(exc)))
        except sqlite3.Error as exc:
            raise BackendError(
                f"cannot read SQLite database {os.fspath(path)!r}: {exc}"
            ) from exc
        return tuple(problems)
    finally:
        conn.close()

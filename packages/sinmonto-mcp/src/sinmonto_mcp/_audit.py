"""The audit log: one JSON object per line (JSON Lines)."""

from __future__ import annotations

import base64
import dataclasses
import json
import os
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

REDACTED = "<redacted>"


def _default(value: Any) -> Any:
    if isinstance(value, (Decimal, UUID)):
        return str(value)
    if isinstance(value, bytes):
        return {"bytes_base64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, (set, frozenset)):
        return sorted((_plain(v) for v in value), key=repr)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    return repr(value)


def _plain(value: Any) -> Any:
    """Frozen containers and other values as plain JSON-ready objects."""
    if isinstance(value, Mapping):
        return {str(k) if not isinstance(k, str) else k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_plain(v) for v in value), key=repr)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return _default(value)


def redact_arguments(arguments: Mapping[str, Any]) -> dict[str, str]:
    """Keep the argument names, replace every value."""
    return {str(k): REDACTED for k in arguments}


def _is_argument_condition(description: str) -> bool:
    # A field condition is described as "<field> <operator> <reference>".
    return description.startswith("arg.") or description.startswith("arguments ")


def _redact_condition(node: dict[str, Any]) -> dict[str, Any]:
    node = dict(node)
    if node.get("kind") == "field" and _is_argument_condition(node.get("description", "")) \
            and node.get("actual_value") is not None:
        node["actual_value"] = REDACTED
    node["children"] = [_redact_condition(c) for c in node.get("children", ())]
    return node


def trace_as_dict(trace: Any, redact: bool) -> dict[str, Any]:
    """A ``DecisionTrace`` as plain data, values read from the call's
    arguments replaced when ``redact`` is true."""
    data = _plain(dataclasses.asdict(trace))
    if redact:
        data["rule_traces"] = [
            {**rt, "condition_tree": _redact_condition(rt["condition_tree"])}
            for rt in data["rule_traces"]
        ]
    return data


#: Retention defaults (constitution: every store of DecisionTrace has a
#: retention policy, max-count or max-age; both are applied here).
DEFAULT_MAX_RECORDS = 10_000
DEFAULT_MAX_AGE_DAYS = 30
_SECONDS_PER_DAY = Decimal(86_400)
_MAX_SWEEP_INTERVAL = Decimal(3_600)


class AuditLog:
    """Appends JSON lines to a file, flushed after each line (no fsync), with
    a retention policy on the number and on the age of the records.

    - **Count**: when the current file holds ``max_records`` records, it
      becomes ``<name>.1`` (replacing the previous archive) and a new file
      starts. At most ``2 * max_records`` records are on disk.
    - **Age**: a record whose ``timestamp`` is older than
      ``clock.now() - max_age`` is removed, from the current file and from the
      archive, by a sweep that runs at the first write after startup and then
      at most every ``min(1 hour, max_age / 10)`` of clock time, at a write.
      Time comes from the injected clock, never from the system directly.
      Lines without a readable timestamp are kept (they are still bounded by
      the count).

    One guard process per audit file. ``write`` raises ``OSError`` when the
    line cannot be written: the guard then refuses the call.
    """

    def __init__(self, path: Path, *, clock: Any = None,
                 max_records: int = DEFAULT_MAX_RECORDS,
                 max_age: Decimal = DEFAULT_MAX_AGE_DAYS * _SECONDS_PER_DAY) -> None:
        if type(max_records) is not int or max_records < 1:
            raise ValueError("max_records must be an int >= 1")
        if type(max_age) is not Decimal or not max_age.is_finite() or max_age <= 0:
            raise ValueError("max_age must be a finite Decimal > 0 (seconds)")
        self.path = path
        self.archive = path.with_name(path.name + ".1")
        self.max_records = max_records
        self.max_age = max_age
        self._clock = clock
        self._sweep_interval = min(_MAX_SWEEP_INTERVAL, max_age / 10)
        self._last_sweep: Decimal | None = None
        self._count: int | None = None
        self._lock = threading.Lock()

    def write(self, record: Mapping[str, Any]) -> None:
        line = json.dumps(_plain(record), ensure_ascii=True, default=_default,
                          separators=(",", ":"))
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._sweep_if_due()
            if self._count is None:
                self._count = _count_lines(self.path)
            if self._count >= self.max_records:
                os.replace(self.path, self.archive)
                self._count = 0
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
            self._count += 1

    def _sweep_if_due(self) -> None:
        if self._clock is None:
            return
        now = self._clock.now()
        if self._last_sweep is not None and now - self._last_sweep < self._sweep_interval:
            return
        self._last_sweep = now
        cutoff = now - self.max_age
        for path in (self.archive, self.path):
            kept = _remove_expired(path, cutoff)
            if path == self.path and kept is not None:
                self._count = kept


def _count_lines(path: Path) -> int:
    try:
        with open(path, "rb") as f:
            return sum(1 for _ in f)
    except FileNotFoundError:
        return 0


def _expired(line: str, cutoff: Decimal) -> bool:
    try:
        ts = Decimal(json.loads(line)["timestamp"])
    except Exception:
        return False  # unreadable: kept, still bounded by the count
    return ts.is_finite() and ts < cutoff


def _remove_expired(path: Path, cutoff: Decimal) -> int | None:
    """Rewrite ``path`` without its expired lines (atomically, mode 0600).
    Returns the number of lines kept, or None if the file does not exist."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except FileNotFoundError:
        return None
    kept = [line for line in lines if not _expired(line, cutoff)]
    if len(kept) == len(lines):
        return len(kept)
    if not kept and path.name.endswith(".1"):
        path.unlink()
        return 0
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.writelines(kept)
        f.flush()
    os.replace(tmp, path)
    return len(kept)


def utc_iso(seconds: Decimal) -> str:
    return datetime.fromtimestamp(float(seconds), tz=timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")

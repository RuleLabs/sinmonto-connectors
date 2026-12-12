"""The audit log: one JSON object per line (JSON Lines), each line chained to
the previous one by its SHA-256 digest."""

from __future__ import annotations

import base64
import dataclasses
import enum
import hashlib
import json
import math
import os
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from sinmonto import codec

from ._clock import GuardClock, decimal_text, exact_mul, exact_sub
from ._verdicts import failure_type

REDACTED = "<redacted>"
#: ``prev`` of the first line of a new audit log.
GENESIS = "0" * 64


# -- values as plain JSON ------------------------------------------------------

def _sort_key(value: Any) -> str:
    try:
        return codec.encode(value)
    except (TypeError, ValueError):
        return repr(value)


def plain(value: Any) -> Any:
    """A value as plain JSON data, deterministic and independent of the
    decimal context: Decimal as canonical text, non-finite floats and bytes
    as tagged objects, sets sorted by their canonical encoding, a mapping with
    a non-text key as a list of pairs."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        return {"float": "nan" if value != value else ("inf" if value > 0 else "-inf")}
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return {"bytes_base64": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, datetime):
        return value.isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, enum.Enum):
        return plain(value.value)
    if isinstance(value, Mapping):
        if all(type(k) is str for k in value):
            return {k: plain(v) for k, v in value.items()}
        return {"mapping": [[plain(k), plain(v)] for k, v in value.items()]}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return [plain(v) for v in sorted(value, key=_sort_key)]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    return repr(value)


def redact_arguments(arguments: Mapping[str, Any]) -> dict[str, str]:
    """Keep the argument names, replace every value."""
    return {str(k): REDACTED for k in arguments}


def _is_argument_condition(description: str) -> bool:
    # A field condition is described as "<field> <operator> <reference>" or
    # "<field> exists".
    return description.startswith("arg.") or description.startswith("arguments ")


def _redact_condition(node: Any) -> Any:
    if not isinstance(node, dict):
        return node
    node = dict(node)
    if node.get("kind") == "field" and _is_argument_condition(node.get("description", "")) \
            and node.get("actual_value") is not None:
        node["actual_value"] = REDACTED
    node["children"] = [_redact_condition(c) for c in node.get("children", ())]
    return node


def trace_as_dict(trace: Any, redact: bool) -> dict[str, Any]:
    """A ``DecisionTrace`` as plain data. With ``redact``, the values read from
    the call's arguments are replaced, and so is the message of an exception
    raised by a rule (it can quote them): its type is kept."""
    data = plain(trace)
    if redact:
        data["rule_traces"] = [
            {**rt, "condition_tree": _redact_condition(rt["condition_tree"]),
             "error": None if rt.get("error") is None
             else f"{failure_type(rt['error'])}: {REDACTED}"}
            for rt in data["rule_traces"]
        ]
    return data


# -- the log -------------------------------------------------------------------------

#: Retention defaults (constitution: every store of DecisionTrace has a
#: retention policy, max-count or max-age; both are applied here).
DEFAULT_MAX_RECORDS = 10_000
DEFAULT_MAX_AGE_DAYS = 30
_SECONDS_PER_DAY = Decimal(86_400)
_MAX_SWEEP_INTERVAL = Decimal(3_600)


def digest(line: str) -> str:
    """SHA-256 of a line of the log: its bytes, without the end of line (lines
    are read with ``surrogateescape``, so any byte sequence round-trips)."""
    return hashlib.sha256(line.encode("utf-8", "surrogateescape")).hexdigest()


def _fsync_dir(directory: Path) -> None:
    if sys.platform == "win32":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _timestamp(line: str) -> Decimal | None:
    try:
        ts = Decimal(json.loads(line)["timestamp"])
    except Exception:
        return None
    return ts if ts.is_finite() else None


class AuditLog:
    """Appends JSON lines to a file, with a hash chain and a retention policy.

    - **Chain.** Each line carries ``prev``, the SHA-256 of the previous line
      (``GENESIS`` for the first line of a new log); the first line of the
      current file is chained to the last line of the archive. ``verify_chain``
      checks it. A chain detects a line changed, removed or inserted in the
      middle of the log, not a log rewritten whole by someone who can write
      the file: copy the head digest elsewhere to detect that.
    - **Time.** The log stamps each line (``time``, ``timestamp``) with its
      clock, never going backwards from the last line written.
    - **Count.** When the current file holds ``max_records`` lines, it becomes
      ``<name>.1`` (replacing the previous archive) and a new file starts. At
      most ``2 * max_records`` lines are on disk.
    - **Age.** The lines older than ``clock.now() - max_age`` (computed
      exactly) are removed, from the archive then from the current file, by a
      sweep that runs at the first write and then at most every
      ``min(1 hour, max_age / 10)`` of clock time. Stamps never go backwards,
      so the expired lines are the first lines of the log: removing them
      keeps the chain of the remaining lines intact. A line without a
      readable timestamp is removed only when a later line is expired.
    - **Durability.** With ``fsync=True`` (the default), each line is on disk
      when ``write`` returns, and so is each new or rewritten file.

    One guard process per audit file. ``write`` raises ``OSError`` when the
    line cannot be written: the guard then refuses the call.
    """

    def __init__(self, path: Path, *, clock: Any = None,
                 max_records: int = DEFAULT_MAX_RECORDS,
                 max_age: Decimal = DEFAULT_MAX_AGE_DAYS * _SECONDS_PER_DAY,
                 fsync: bool = True) -> None:
        if type(max_records) is not int or max_records < 1:
            raise ValueError("max_records must be an int >= 1")
        if type(max_age) is not Decimal or not max_age.is_finite() or max_age <= 0:
            raise ValueError("max_age must be a finite Decimal > 0 (seconds)")
        if type(fsync) is not bool:
            raise ValueError("fsync must be True or False")
        self.path = Path(path)
        self.archive = self.path.with_name(self.path.name + ".1")
        self.max_records = max_records
        self.max_age = max_age
        self.fsync = fsync
        self._clock = clock if clock is not None else GuardClock()
        self._sweep_interval = min(_MAX_SWEEP_INTERVAL, exact_mul(max_age, Decimal("0.1")))
        self._last_sweep: Decimal | None = None
        self._count: int | None = None
        self._head: str | None = None          # digest of the last line written
        self._last_time: Decimal | None = None
        self._lock = threading.Lock()

    def write(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """Stamp, chain and append one record; return the record as written."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self._count is None:
                self._open()
            now = self._clock.now()
            if self._last_time is not None and now < self._last_time:
                now = self._last_time
            self._sweep_if_due(now)
            if self._count >= self.max_records:
                os.replace(self.path, self.archive)
                if self.fsync:
                    _fsync_dir(self.path.parent)
                self._count = 0
            data = {"prev": self._head, "time": utc_iso(now), "timestamp": decimal_text(now)}
            for key, value in plain(dict(record)).items():
                if key in data:
                    raise ValueError(f"the audit log sets {key!r} itself")
                data[key] = value
            line = json.dumps(data, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
            created = not self.path.exists()
            self._append(line + "\n")
            if created and self.fsync:
                _fsync_dir(self.path.parent)
            self._head = digest(line)
            self._last_time = now
            self._count += 1
            return data

    def _append(self, text: str) -> None:
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, text.encode("utf-8", "surrogateescape"))
            if self.fsync:
                os.fsync(fd)
        finally:
            os.close(fd)

    def _open(self) -> None:
        """Read the end of the log: line count, head digest, last stamp. A
        last line cut by a crash is ended, so that it stays visible and the
        chain goes on from it."""
        lines = _read_lines(self.path)
        if lines and not lines[-1].endswith("\n"):
            self._append("\n")
            lines[-1] += "\n"
        self._count = len(lines)
        archived = _read_lines(self.archive)
        tail = lines or archived
        self._head = digest(tail[-1].rstrip("\n")) if tail else GENESIS
        stamps = [t for t in map(_timestamp, archived + lines) if t is not None]
        self._last_time = max(stamps) if stamps else None

    def _sweep_if_due(self, now: Decimal) -> None:
        if self._last_sweep is not None and exact_sub(now, self._last_sweep) < self._sweep_interval:
            return
        self._last_sweep = now
        cutoff = exact_sub(now, self.max_age)
        for path in (self.archive, self.path):
            kept = self._remove_expired(path, cutoff)
            if path == self.path and kept is not None:
                self._count = kept

    def _remove_expired(self, path: Path, cutoff: Decimal) -> int | None:
        """Remove the expired first lines of ``path`` (atomically, mode 0600).
        Returns the number of lines kept, or None if the file does not exist."""
        lines = _read_lines(path)
        if not lines and not path.exists():
            return None
        cut = 0
        for i, line in enumerate(lines):
            ts = _timestamp(line)
            if ts is None:
                continue
            if ts < cutoff:
                cut = i + 1
            else:
                break
        if cut == 0:
            return len(lines)
        kept = lines[cut:]
        if not kept and path == self.archive:
            path.unlink()
            return 0
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, "".join(kept).encode("utf-8", "surrogateescape"))
            if self.fsync:
                os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
        if self.fsync:
            _fsync_dir(path.parent)
        return len(kept)


def _read_lines(path: Path) -> list[str]:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
            return f.readlines()
    except FileNotFoundError:
        return []


def utc_iso(seconds: Decimal) -> str:
    return datetime.fromtimestamp(float(seconds), tz=timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


# -- verification --------------------------------------------------------------------

@dataclass(frozen=True)
class ChainReport:
    """The result of ``verify_chain``.

    ``lines`` is the number of lines read (archive and current file),
    ``unchained`` the number of lines written before the chain existed
    (sinmonto-mcp 0.1), ``anchor`` the ``prev`` of the first chained line
    (``GENESIS`` if the log was never trimmed), ``head`` the digest of the
    last line, and ``problems`` one message per broken link or unreadable
    line. The chain is intact when ``problems`` is empty.
    """

    lines: int
    unchained: int
    anchor: str | None
    head: str | None
    problems: tuple[str, ...]


def verify_chain(path: Path) -> ChainReport:
    """Check the hash chain of an audit log and of its archive (``<path>.1``).

    Raises ``FileNotFoundError`` when neither file exists.
    """
    path = Path(path)
    archive = path.with_name(path.name + ".1")
    files = [(p, _read_lines(p)) for p in (archive, path) if p.exists()]
    if not files:
        raise FileNotFoundError(f"no audit log at {path}")
    problems: list[str] = []
    previous: str | None = None    # text of the previous line
    anchor: str | None = None
    chained = False
    unchained = total = 0
    for file, lines in files:
        for number, raw in enumerate(lines, 1):
            total += 1
            where = f"{file.name} line {number}"
            if not raw.endswith("\n"):
                problems.append(f"{where}: incomplete line (no end of line)")
            line = raw.rstrip("\n")
            try:
                data = json.loads(line)
            except ValueError:
                data = None
            prev = data.get("prev") if isinstance(data, dict) else None
            if data is None or not isinstance(data, dict):
                problems.append(f"{where}: not a JSON object")
            elif "prev" not in data and not chained:
                unchained += 1
            elif not isinstance(prev, str):
                problems.append(f"{where}: no valid prev digest")
            elif not chained:
                chained = True
                anchor = prev
                if previous is not None and prev != digest(previous):
                    problems.append(f"{where}: prev does not match the previous line")
            elif previous is None or prev != digest(previous):
                problems.append(f"{where}: prev does not match the previous line")
            previous = line
    return ChainReport(total, unchained, anchor, digest(previous) if previous is not None else None,
                       tuple(problems))

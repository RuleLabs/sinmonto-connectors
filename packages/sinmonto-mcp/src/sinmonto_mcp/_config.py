"""Guard configuration: a TOML file, validated strictly (unknown keys are
errors, so a typo cannot silently weaken the policy)."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from ._audit import DEFAULT_MAX_AGE_DAYS, DEFAULT_MAX_RECORDS
from ._verdicts import ALLOW, DENY, REQUIRE_APPROVAL

_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DEFAULT_VERDICTS = {"deny": DENY, "allow": ALLOW, "require_approval": REQUIRE_APPROVAL}


class ConfigError(ValueError):
    """The configuration file is missing, unreadable or invalid."""


@dataclass(frozen=True)
class UpstreamConfig:
    name: str
    command: str
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    cwd: Path | None = None
    prefix: str = ""


@dataclass(frozen=True)
class GuardConfig:
    config_path: Path
    policy_path: Path
    policy_settings: Mapping[str, Any]
    default_verdict: str
    entity_id: str
    state_backend: str
    state_path: Path | None
    state_namespace: str
    audit_path: Path
    redact_arguments: bool
    audit_max_records: int
    audit_max_age: Decimal          # seconds
    approval_timeout: float
    upstreams: tuple[UpstreamConfig, ...]


def _table(data: Mapping[str, Any], key: str, where: str, required: bool = False) -> dict:
    value = data.get(key)
    if value is None:
        if required:
            raise ConfigError(f"{where}: missing [{key}] table")
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: {key} must be a table")
    return value


def _no_unknown(data: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(unknown)}")


def _str(data: Mapping[str, Any], key: str, where: str, default: str | None = None,
         required: bool = False) -> str | None:
    value = data.get(key, default)
    if value is None:
        if required:
            raise ConfigError(f"{where}: missing {key}")
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{where}: {key} must be a string")
    return value


def _path(base: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path)


def load_config(path: str | Path) -> GuardConfig:
    """Read and validate a guard configuration file.

    Relative paths (policy, audit file, state file, upstream ``cwd``) are
    resolved against the directory of the configuration file, not the
    current directory: an MCP client starts the guard from a directory that
    cannot be predicted.
    """
    config_path = Path(path).expanduser().resolve()
    try:
        with open(config_path, "rb") as f:
            data = tomllib.load(f)
    except OSError as exc:
        raise ConfigError(f"cannot read configuration {config_path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {config_path}: {exc}") from exc
    base = config_path.parent
    where = str(config_path)
    _no_unknown(data, {"policy", "session", "state", "audit", "approval", "upstream"}, where)

    policy = _table(data, "policy", where, required=True)
    _no_unknown(policy, {"path", "default_verdict", "settings"}, f"{where} [policy]")
    policy_path = _path(base, _str(policy, "path", f"{where} [policy]", required=True))
    default_name = _str(policy, "default_verdict", f"{where} [policy]", default="deny")
    if default_name not in _DEFAULT_VERDICTS:
        raise ConfigError(
            f"{where} [policy]: default_verdict must be one of "
            f"{', '.join(_DEFAULT_VERDICTS)}"
        )
    settings = _table(policy, "settings", f"{where} [policy]")

    session = _table(data, "session", where)
    _no_unknown(session, {"entity_id"}, f"{where} [session]")
    entity_id = _str(session, "entity_id", f"{where} [session]", default="default")
    if not entity_id:
        raise ConfigError(f"{where} [session]: entity_id must not be empty")

    state = _table(data, "state", where)
    _no_unknown(state, {"backend", "path", "namespace"}, f"{where} [state]")
    backend = _str(state, "backend", f"{where} [state]", default="memory")
    if backend not in ("memory", "sqlite"):
        raise ConfigError(f"{where} [state]: backend must be 'memory' or 'sqlite'")
    state_path_text = _str(state, "path", f"{where} [state]")
    if backend == "sqlite" and not state_path_text:
        raise ConfigError(f"{where} [state]: path is required with backend = 'sqlite'")
    if backend == "memory" and state_path_text:
        raise ConfigError(f"{where} [state]: path is only used with backend = 'sqlite'")
    namespace = _str(state, "namespace", f"{where} [state]", default="")

    audit = _table(data, "audit", where, required=True)
    _no_unknown(audit, {"path", "redact_arguments", "max_records", "max_age_days"},
                f"{where} [audit]")
    audit_path = _path(base, _str(audit, "path", f"{where} [audit]", required=True))
    redact = audit.get("redact_arguments", True)
    if not isinstance(redact, bool):
        raise ConfigError(f"{where} [audit]: redact_arguments must be true or false")
    max_records = audit.get("max_records", DEFAULT_MAX_RECORDS)
    if type(max_records) is not int or max_records < 1:
        raise ConfigError(f"{where} [audit]: max_records must be an integer >= 1")
    max_age_days = audit.get("max_age_days", DEFAULT_MAX_AGE_DAYS)
    if isinstance(max_age_days, bool) or not isinstance(max_age_days, (int, float)) \
            or not max_age_days > 0 or max_age_days == float("inf"):
        raise ConfigError(f"{where} [audit]: max_age_days must be a number > 0")

    approval = _table(data, "approval", where)
    _no_unknown(approval, {"timeout_seconds"}, f"{where} [approval]")
    timeout = approval.get("timeout_seconds", 120)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ConfigError(f"{where} [approval]: timeout_seconds must be a number > 0")

    raw_upstreams = data.get("upstream")
    if not isinstance(raw_upstreams, list) or not raw_upstreams:
        raise ConfigError(f"{where}: at least one [[upstream]] server is required")
    upstreams = []
    names: set[str] = set()
    for i, item in enumerate(raw_upstreams):
        uw = f"{where} [[upstream]] #{i + 1}"
        if not isinstance(item, dict):
            raise ConfigError(f"{uw}: must be a table")
        _no_unknown(item, {"name", "command", "args", "env", "cwd", "prefix"}, uw)
        name = _str(item, "name", uw, required=True)
        if not _NAME.match(name):
            raise ConfigError(f"{uw}: name must match {_NAME.pattern}")
        if name in names:
            raise ConfigError(f"{uw}: duplicate upstream name {name!r}")
        names.add(name)
        command = _str(item, "command", uw, required=True)
        args = item.get("args", [])
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise ConfigError(f"{uw}: args must be a list of strings")
        env = item.get("env", {})
        if not isinstance(env, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in env.items()
        ):
            raise ConfigError(f"{uw}: env must be a table of strings")
        cwd_text = _str(item, "cwd", uw)
        prefix = _str(item, "prefix", uw, default="")
        upstreams.append(UpstreamConfig(
            name=name, command=command, args=tuple(args),
            env=MappingProxyType(dict(env)),
            cwd=_path(base, cwd_text) if cwd_text else None, prefix=prefix,
        ))

    return GuardConfig(
        config_path=config_path,
        policy_path=policy_path,
        policy_settings=MappingProxyType(settings),
        default_verdict=_DEFAULT_VERDICTS[default_name],
        entity_id=entity_id,
        state_backend=backend,
        state_path=_path(base, state_path_text) if state_path_text else None,
        state_namespace=namespace,
        audit_path=audit_path,
        redact_arguments=redact,
        audit_max_records=max_records,
        audit_max_age=Decimal(str(max_age_days)) * Decimal(86_400),
        approval_timeout=float(timeout),
        upstreams=tuple(upstreams),
    )

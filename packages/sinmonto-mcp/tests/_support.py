"""Helpers for the sinmonto-mcp tests."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import textwrap
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

TESTS = Path(__file__).resolve().parent
REPO_ROOT = TESTS.parents[2]
CONFORMANCE = REPO_ROOT / "conformance"
if str(CONFORMANCE) not in sys.path:
    sys.path.insert(0, str(CONFORMANCE))

FAKE_UPSTREAM = TESTS / "fake_upstream.py"
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
TEST_POLICY = TESTS / "policies" / "test_policy.py"
EXAMPLES = TESTS.parent / "examples"


def toml_value(value: Any) -> str:
    return json.dumps(value)  # JSON strings, numbers, booleans and arrays are TOML


class Workspace:
    """A temporary directory with a guard configuration file."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="sinmonto-mcp-"))
        self.upstream_log = self.dir / "upstream.jsonl"
        self.audit = self.dir / "audit.jsonl"
        self.config = self.dir / "guard.toml"

    def cleanup(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def write_policy(self, source: str, name: str = "policy.py") -> Path:
        path = self.dir / name
        path.write_text(textwrap.dedent(source), encoding="utf-8")
        return path

    def write_config(self, *, policy: Path = TEST_POLICY, settings: dict | None = None,
                     default_verdict: str | None = None, redact: bool | None = None,
                     audit: Path | str | None = None, state: dict | None = None,
                     timeout: float = 5, entity_id: str | None = None,
                     upstreams: list[dict] | None = None, fsync: str | None = None,
                     limits: dict | None = None) -> Path:
        lines = ["[policy]", f"path = {toml_value(str(policy))}"]
        if default_verdict:
            lines.append(f"default_verdict = {toml_value(default_verdict)}")
        lines.append("[policy.settings]")
        for key, value in (settings if settings is not None else {"workdir": "/work"}).items():
            lines.append(f"{key} = {toml_value(value)}")
        if entity_id:
            lines += ["[session]", f"entity_id = {toml_value(entity_id)}"]
        if state:
            lines.append("[state]")
            lines += [f"{k} = {toml_value(v)}" for k, v in state.items()]
        lines += ["[audit]", f"path = {toml_value(str(audit or self.audit))}"]
        if redact is not None:
            lines.append(f"redact_arguments = {toml_value(redact)}")
        if fsync is not None:
            lines.append(f"fsync = {toml_value(fsync)}")
        if limits:
            lines.append("[limits]")
            lines += [f"{k} = {toml_value(v)}" for k, v in limits.items()]
        lines += ["[approval]", f"timeout_seconds = {toml_value(timeout)}"]
        for up in upstreams if upstreams is not None else [{"name": "fake"}]:
            env = {"FAKE_UPSTREAM_LOG": str(self.upstream_log), **up.get("env", {})}
            lines += [
                "[[upstream]]",
                f"name = {toml_value(up['name'])}",
                f"command = {toml_value(sys.executable)}",
                f"args = {toml_value([str(FAKE_UPSTREAM)])}",
                "env = { " + ", ".join(f"{k} = {toml_value(v)}" for k, v in env.items()) + " }",
            ]
            if "prefix" in up:
                lines.append(f"prefix = {toml_value(up['prefix'])}")
        self.config.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.config

    def upstream_calls(self) -> list[dict]:
        if not self.upstream_log.exists():
            return []
        return [json.loads(line) for line in self.upstream_log.read_text().splitlines()]

    def audit_records(self) -> list[dict]:
        if not self.audit.exists():
            return []
        return [json.loads(line) for line in self.audit.read_text().splitlines()]


def fake_specs(names: list[str] | None = None, upstream: str = "fake",
               prefix: str = "") -> list[Any]:
    """The specs of the fake upstream's tools, as the guard builds them."""
    from fake_upstream import TOOLS

    from sinmonto_mcp._schema import tool_spec

    return [tool_spec(prefix + name, upstream, name, TOOLS[name][1])
            for name in (names if names is not None else list(TOOLS))]


def child_env() -> dict[str, str]:
    """Environment for a guard subprocess: the same import path as the tests."""
    return {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}


@asynccontextmanager
async def guard_client(config: Path, mode: str = "legacy", elicitation: Any = None
                       ) -> AsyncIterator[Any]:
    """A scripted MCP client talking to a guard started over stdio."""
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    params = StdioServerParameters(
        command=sys.executable, args=["-m", "sinmonto_mcp", "--config", str(config)],
        env=child_env())
    kwargs: dict[str, Any] = {"mode": mode, "cache": None}
    if elicitation is not None:
        kwargs["elicitation_callback"] = elicitation
    async with Client(params, **kwargs) as client:
        yield client

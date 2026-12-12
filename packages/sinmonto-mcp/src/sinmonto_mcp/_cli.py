"""Command line.

- ``sinmonto-mcp --config guard.toml [--check]``: run the guard on stdio;
- ``sinmonto-mcp verify-audit AUDIT_FILE``: check the hash chain of an audit
  log (and of its archive).
"""

from __future__ import annotations

import argparse
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Sequence

import anyio
import mcp_types as types

from ._audit import GENESIS, verify_chain
from ._clock import GuardClock
from ._config import ConfigError, GuardConfig, load_config
from ._guard import Guard, StartupError, audit_log, record_startup_failure


def _fail_startup(config: GuardConfig, error: str) -> int:
    sys.stderr.write(f"sinmonto-mcp: cannot start: {error}\n")
    record_startup_failure(audit_log(config, GuardClock()), error)
    return 1


async def _serve(config: GuardConfig, check: bool) -> int:
    from . import __version__
    from ._proxy import GuardServer, connect_upstreams

    async with AsyncExitStack() as stack:
        try:
            registry = await connect_upstreams(
                config.upstreams, stack,
                types.Implementation(name="sinmonto-mcp", version=__version__))
            # The policy is compiled against the input schemas of the tools.
            guard = Guard(config, [entry.spec for entry in registry.values()])
        except StartupError as exc:
            return _fail_startup(config, str(exc))
        if check:
            sys.stderr.write(
                f"sinmonto-mcp: configuration OK; policy {config.policy_path} compiled; "
                f"{len(registry)} tool(s) exposed:\n")
            for name, entry in registry.items():
                sys.stderr.write(f"  {name}  (server {entry.upstream!r}, tool {entry.name!r})\n")
            undecidable = guard.unknown_rules()
            if undecidable:
                sys.stderr.write(
                    "rules that can be UNKNOWN (an optional argument absent, values that "
                    "cannot be compared); when one of them cannot decide, the call is "
                    "refused:\n")
                for rule_id in undecidable:
                    sys.stderr.write(f"  {rule_id}\n")
            return 0
        await GuardServer(guard, registry).run_stdio()
    return 0


def verify_audit(path: str) -> int:
    """Print the state of the hash chain of an audit log. Exit status: 0 if
    the chain is intact, 1 if not, 2 if there is no log to check."""
    try:
        report = verify_chain(Path(path))
    except (FileNotFoundError, OSError) as exc:
        sys.stderr.write(f"sinmonto-mcp: {exc}\n")
        return 2
    for problem in report.problems:
        sys.stdout.write(f"{problem}\n")
    sys.stdout.write(f"lines: {report.lines}\n")
    if report.unchained:
        sys.stdout.write(f"lines written before the chain (sinmonto-mcp 0.1): "
                         f"{report.unchained}\n")
    if report.anchor is not None:
        start = "start of the log" if report.anchor == GENESIS else report.anchor
        sys.stdout.write(f"chained from: {start}\n")
    sys.stdout.write(f"head: {report.head}\n")
    if report.problems:
        sys.stderr.write(f"sinmonto-mcp: the audit chain is broken "
                         f"({len(report.problems)} problem(s))\n")
        return 1
    sys.stderr.write("sinmonto-mcp: the audit chain is intact; keep the head digest "
                     "elsewhere to detect a rewrite of the whole log\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    from . import __version__

    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["verify-audit"]:
        parser = argparse.ArgumentParser(
            prog="sinmonto-mcp verify-audit",
            description="Check the hash chain of a sinmonto-mcp audit log and of its "
                        "archive (<file>.1), and print the digest of its last line.")
        parser.add_argument("audit_file", help="path of the audit log ([audit] path)")
        return verify_audit(parser.parse_args(args[1:]).audit_file)

    parser = argparse.ArgumentParser(
        prog="sinmonto-mcp",
        description="MCP guard: every tool call is decided by a sinmonto policy "
                    "before it reaches the upstream MCP servers. Speaks MCP on stdio. "
                    "Also: sinmonto-mcp verify-audit AUDIT_FILE.",
    )
    parser.add_argument("--config", required=True, help="path of the TOML configuration")
    parser.add_argument("--check", action="store_true",
                        help="load the configuration, start the upstream servers, compile "
                             "the policy against their tools, list the exposed tools on "
                             "stderr, then exit")
    parser.add_argument("--version", action="version", version=f"sinmonto-mcp {__version__}")
    parsed = parser.parse_args(args)
    try:
        config = load_config(parsed.config)
    except ConfigError as exc:
        sys.stderr.write(f"sinmonto-mcp: {exc}\n")
        return 2
    return anyio.run(_serve, config, parsed.check)

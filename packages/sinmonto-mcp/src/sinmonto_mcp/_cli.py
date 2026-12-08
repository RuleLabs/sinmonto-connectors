"""Command line: ``sinmonto-mcp --config guard.toml``."""

from __future__ import annotations

import argparse
import sys
from contextlib import AsyncExitStack
from typing import Sequence

import anyio
import mcp_types as types

from ._clock import GuardClock
from ._config import ConfigError, GuardConfig, load_config
from ._guard import Guard, StartupError, audit_log, record_startup_failure


def _fail_startup(config: GuardConfig, error: str, guard: Guard | None = None) -> int:
    sys.stderr.write(f"sinmonto-mcp: cannot start: {error}\n")
    if guard is not None:
        guard.record_startup_failure(error)
    else:
        clock = GuardClock()
        record_startup_failure(audit_log(config, clock), error, clock.now())
    return 1


async def _serve(config: GuardConfig, check: bool) -> int:
    from . import __version__
    from ._proxy import GuardServer, connect_upstreams

    try:
        guard = Guard(config)
    except StartupError as exc:
        return _fail_startup(config, str(exc))
    async with AsyncExitStack() as stack:
        try:
            registry = await connect_upstreams(
                config.upstreams, stack,
                types.Implementation(name="sinmonto-mcp", version=__version__))
        except StartupError as exc:
            return _fail_startup(config, str(exc), guard)
        if check:
            sys.stderr.write(
                f"sinmonto-mcp: configuration OK; policy {config.policy_path} compiled; "
                f"{len(registry)} tool(s) exposed:\n")
            for name, entry in registry.items():
                sys.stderr.write(f"  {name}  (server {entry.upstream!r}, tool {entry.name!r})\n")
            return 0
        await GuardServer(guard, registry).run_stdio()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    from . import __version__

    parser = argparse.ArgumentParser(
        prog="sinmonto-mcp",
        description="MCP guard: every tool call is decided by a sinmonto policy "
                    "before it reaches the upstream MCP servers. Speaks MCP on stdio.",
    )
    parser.add_argument("--config", required=True, help="path of the TOML configuration")
    parser.add_argument("--check", action="store_true",
                        help="load the configuration and the policy, start the upstream "
                             "servers, list the exposed tools on stderr, then exit")
    parser.add_argument("--version", action="version", version=f"sinmonto-mcp {__version__}")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        sys.stderr.write(f"sinmonto-mcp: {exc}\n")
        return 2
    return anyio.run(_serve, config, args.check)

"""Policy loading: the convention shared with sinmonto-mcp.

A policy is a Python file that defines ``register(engine, settings)``. The
loader below follows the same steps as sinmonto-mcp's (that package cannot be
a dependency: it brings the MCP SDK); a test checks that both behave alike.

The command builds the engine itself, so a policy file may also declare, at
module level, what only the engine's constructor accepts:

- ``FACT_SCHEMAS``: a list of ``FactSchema`` (fact schemas, checked by
  ``compile()`` and at each evaluation);
- ``ENGINE_CONFIG``: an ``EngineConfig`` (rule error policy, maximum depth of
  derived signals).

sinmonto-mcp refuses both names: its guard builds the schemas from the
servers' tools and fixes the configuration.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping

from sinmonto import ContextStore, DecisionEngine

#: Module-level names a policy file may define, besides register().
DECLARATIONS = ("FACT_SCHEMAS", "ENGINE_CONFIG")


class PolicyError(Exception):
    """The policy cannot be loaded, registered or compiled."""


def load_policy(path: Path) -> ModuleType:
    """Import a policy file; return the module, which defines
    ``register(engine, settings)``."""
    if not path.is_file():
        raise PolicyError(f"policy file not found: {path}")
    name = "sinmonto_cli_policy_" + hashlib.sha256(str(path).encode()).hexdigest()[:16]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise PolicyError(f"cannot load policy file {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        # stdout carries the command's output: anything a policy prints
        # goes to stderr.
        with contextlib.redirect_stdout(sys.stderr):
            spec.loader.exec_module(module)
    except Exception as exc:
        del sys.modules[name]
        raise PolicyError(f"policy file {path} raised {type(exc).__name__}: {exc}") from exc
    register = getattr(module, "register", None)
    if not callable(register):
        raise PolicyError(f"policy file {path} must define register(engine, settings)")
    return module


def build_engine(path: Path, settings: Mapping[str, Any], *, clock: Any,
                 context_store: ContextStore) -> DecisionEngine:
    """Load the policy, build the engine with its declarations, register its
    rules and compile the engine."""
    module = load_policy(path)
    try:
        engine = DecisionEngine(clock=clock, context_store=context_store,
                                config=getattr(module, "ENGINE_CONFIG", None),
                                schemas=getattr(module, "FACT_SCHEMAS", None))
    except Exception as exc:
        raise PolicyError(
            f"policy {path}: invalid FACT_SCHEMAS or ENGINE_CONFIG: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    try:
        with contextlib.redirect_stdout(sys.stderr):
            module.register(engine, copy.deepcopy(dict(settings)))
            engine.compile()
    except Exception as exc:
        raise PolicyError(
            f"policy {path} failed during register()/compile(): "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    return engine

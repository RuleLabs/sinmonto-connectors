"""Policy loading: the convention shared with sinmonto-mcp.

A policy is a Python file that defines ``register(engine, settings)``. The
loader below follows the same steps as sinmonto-mcp's (that package cannot be
a dependency: it brings the MCP SDK); a test checks that both behave alike.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

from sinmonto import ContextStore, DecisionEngine, Rule


class PolicyError(Exception):
    """The policy cannot be loaded, registered or compiled."""


class RecordingEngine(DecisionEngine):
    """A ``DecisionEngine`` that keeps the list of registered rules.

    ``@rule(engine=...)`` registers through ``engine.add_rule``, so rules
    added by the decorator are recorded too.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.registered_rules: list[Rule] = []

    def add_rule(self, rule: Rule) -> None:
        super().add_rule(rule)  # raises first on a duplicate or a bad rule
        self.registered_rules.append(rule)


def load_policy(path: Path) -> Callable[..., Any]:
    """Import a policy file and return its ``register(engine, settings)``."""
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
    return register


def build_engine(path: Path, settings: Mapping[str, Any], *, clock: Any,
                 context_store: ContextStore) -> RecordingEngine:
    """Load the policy, register its rules and compile the engine."""
    register = load_policy(path)
    engine = RecordingEngine(clock=clock, context_store=context_store)
    try:
        with contextlib.redirect_stdout(sys.stderr):
            register(engine, copy.deepcopy(dict(settings)))
            engine.compile()
    except Exception as exc:
        raise PolicyError(
            f"policy {path} failed during register()/compile(): "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    return engine

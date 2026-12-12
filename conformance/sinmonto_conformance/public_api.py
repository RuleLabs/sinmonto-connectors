"""Check that a package imports from sinmonto only public names.

Public: the names of ``sinmonto.__all__``, and, for a public submodule (a
module listed in ``sinmonto.__all__``, such as ``sinmonto.codec``), the names
of its own ``__all__``. A static (AST) check: it sees ``import sinmonto...``
and ``from sinmonto... import ...`` statements, not dynamic imports.
"""

from __future__ import annotations

import ast
import types
from pathlib import Path

import sinmonto


def _public_modules() -> dict[str, set[str]]:
    """``{"sinmonto.codec": {names of sinmonto.codec.__all__}, ...}``."""
    modules = {}
    for name in sinmonto.__all__:
        value = getattr(sinmonto, name, None)
        if isinstance(value, types.ModuleType):
            modules[f"sinmonto.{name}"] = set(getattr(value, "__all__", ()))
    return modules


def sinmonto_import_violations(package_dir: Path) -> list[str]:
    """Return one line per forbidden import found under ``package_dir``."""
    allowed = set(sinmonto.__all__)
    modules = _public_modules()
    problems: list[str] = []
    for source in sorted(package_dir.rglob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        for node in ast.walk(tree):
            where = f"{source.name}:{getattr(node, 'lineno', '?')}"
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                if node.module == "sinmonto":
                    for alias in node.names:
                        if alias.name not in allowed:
                            problems.append(f"{where}: sinmonto.{alias.name} is not public")
                elif node.module in modules:
                    for alias in node.names:
                        if alias.name not in modules[node.module]:
                            problems.append(
                                f"{where}: {node.module}.{alias.name} is not public")
                elif node.module.startswith("sinmonto."):
                    problems.append(f"{where}: imports internal module {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("sinmonto.") and alias.name not in modules:
                        problems.append(f"{where}: imports internal module {alias.name}")
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                    and node.value.id == "sinmonto" and node.attr not in allowed:
                problems.append(f"{where}: uses sinmonto.{node.attr}, not public")
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute) \
                    and isinstance(node.value.value, ast.Name) \
                    and node.value.value.id == "sinmonto" \
                    and f"sinmonto.{node.value.attr}" in modules \
                    and node.attr not in modules[f"sinmonto.{node.value.attr}"]:
                problems.append(
                    f"{where}: uses sinmonto.{node.value.attr}.{node.attr}, not public")
    return problems

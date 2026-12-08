"""Check that a package imports from sinmonto only names of ``sinmonto.__all__``.

A static (AST) check: it sees ``import sinmonto...`` and
``from sinmonto... import ...`` statements, not dynamic imports.
"""

from __future__ import annotations

import ast
from pathlib import Path

import sinmonto


def sinmonto_import_violations(package_dir: Path) -> list[str]:
    """Return one line per forbidden import found under ``package_dir``."""
    allowed = set(sinmonto.__all__)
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
                elif node.module.startswith("sinmonto."):
                    problems.append(f"{where}: imports internal module {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("sinmonto."):
                        problems.append(f"{where}: imports internal module {alias.name}")
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                    and node.value.id == "sinmonto" and node.attr not in allowed:
                problems.append(f"{where}: uses sinmonto.{node.attr}, not public")
    return problems

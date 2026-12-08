"""Helpers for the sinmonto-cli tests: run the real command."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TESTS = Path(__file__).resolve().parent
PACKAGE = TESTS.parent
REPO_ROOT = PACKAGE.parents[1]
EXAMPLES = PACKAGE / "examples"
CONFORMANCE = REPO_ROOT / "conformance"
if str(CONFORMANCE) not in sys.path:
    sys.path.insert(0, str(CONFORMANCE))


def command_env(extra_path: str | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    if extra_path:
        env["PATH"] = extra_path + os.pathsep + env.get("PATH", "")
    return env


def installed_script() -> str | None:
    """The ``sinmonto`` script installed next to this Python (wheel install)."""
    return shutil.which("sinmonto", path=os.path.dirname(sys.executable))


def sinmonto_command() -> list[str]:
    script = installed_script()
    return [script] if script else [sys.executable, "-m", "sinmonto_cli"]


def run(*args: str, input: str | None = None, cwd: Path | None = None
        ) -> subprocess.CompletedProcess:
    return subprocess.run([*sinmonto_command(), *args], input=input, capture_output=True,
                          text=True, env=command_env(), cwd=cwd or PACKAGE, timeout=120)


class PathShim:
    """A directory holding a ``sinmonto`` command, to put first on PATH, so
    that shell and Node examples run the command under test."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="sinmonto-cli-bin-"))
        script = installed_script()
        target = self.dir / "sinmonto"
        if script:
            target.symlink_to(script)
        else:
            target.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m sinmonto_cli "$@"\n')
            target.chmod(0o755)

    def env(self) -> dict[str, str]:
        return command_env(str(self.dir))

    def cleanup(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

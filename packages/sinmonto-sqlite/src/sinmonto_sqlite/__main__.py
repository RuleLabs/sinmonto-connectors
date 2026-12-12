"""``python -m sinmonto_sqlite verify PATH``: list the rows of a database file
that cannot be read back. Exit code 0: every row is readable; 1: at least one
row is not; 2: the file cannot be checked."""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

from sinmonto import BackendError

from ._verify import verify


def main(argv: Sequence[str] | None = None) -> int:
    from . import __version__

    parser = argparse.ArgumentParser(
        prog="python -m sinmonto_sqlite",
        description="Tools for sinmonto-sqlite database files.",
    )
    parser.add_argument("--version", action="version", version=f"sinmonto-sqlite {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    check = sub.add_parser(
        "verify",
        help="read every context and fact without writing, list the rows that "
             "cannot be read back",
    )
    check.add_argument("path", metavar="PATH", help="the database file")
    args = parser.parse_args(argv)
    try:
        problems = verify(args.path)
    except BackendError as exc:
        sys.stderr.write(f"sinmonto-sqlite: {exc}\n")
        return 2
    for p in problems:
        sys.stdout.write(f"{p.table}\tnamespace={p.namespace!r}\tkey={p.key!r}\t{p.reason}\n")
    if problems:
        sys.stderr.write(f"sinmonto-sqlite: {len(problems)} row(s) cannot be read back\n")
        return 1
    sys.stderr.write("sinmonto-sqlite: every row can be read back\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Example policy: file writes stay inside a working directory.

Written for a filesystem MCP server whose tools are named like those of the
reference filesystem server (read_text_file, write_file, edit_file,
move_file...). A tool of the lists below that the server does not expose is
ignored; a tool the server exposes but the lists do not name falls to the
default verdict (DENY unless configured otherwise).

What it decides:

- read-only tools are allowed (this policy does not restrict reads: the
  server's own allowed directories do);
- a write is allowed if every path argument (``path``, ``source``,
  ``destination``) is text and stays inside ``workdir`` once ``..``, ``~``
  and existing symbolic links are resolved; otherwise it is refused.

A relative path is resolved against ``workdir``: start the upstream server
in that directory (``cwd`` in its ``[[upstream]]`` table), so that it
resolves relative paths the same way.

Trust boundary: the paths are checked when the call is decided. A symbolic
link created between the decision and the write (by another process, or by
the agent through another tool) is not seen. Keep the server's own allowed
directories as a second barrier: it checks the paths when it writes.

Configuration:

    [policy]
    path = "workdir_writes.py"

    [policy.settings]
    workdir = "/home/me/project"
"""

import os

from sinmonto import rule

from sinmonto_mcp import ALLOW, DENY, allow, allow_rule, calls, deny, exposed_tools

READ_ONLY = frozenset({
    "read_file", "read_text_file", "read_media_file", "read_multiple_files",
    "list_directory", "list_directory_with_sizes", "directory_tree", "search_files",
    "get_file_info", "list_allowed_directories",
})
WRITES = frozenset({"write_file", "edit_file", "create_directory", "move_file"})
PATH_ARGUMENTS = ("path", "source", "destination")


def inside(path, root):
    """True if ``path`` stays inside the directory ``root``, read as given
    and with ``~`` expanded (the server may do either), once ``..`` and the
    existing symbolic links are resolved. A relative path is read from
    ``root``."""
    root = os.path.realpath(root)
    for candidate in {path, os.path.expanduser(path)}:
        target = os.path.realpath(os.path.join(root, candidate))
        if os.path.commonpath([root, target]) != root:
            return False
    return True


def register(engine, settings):
    workdir = settings["workdir"]
    if not isinstance(workdir, str) or not os.path.isabs(workdir):
        raise ValueError("workdir must be an absolute path")
    exposed = exposed_tools(engine)

    if READ_ONLY & exposed:
        @allow_rule(on=calls(sorted(READ_ONLY & exposed)), engine=engine)
        def read_only_tools(ctx, fact):
            return "read-only tool"

    if WRITES & exposed:
        @rule(name="writes_inside_workdir", on=calls(sorted(WRITES & exposed)),
              emits=(ALLOW, DENY), writes=(), derives=False, engine=engine)
        def writes_inside_workdir(ctx, fact):
            arguments = fact.payload["arguments"]
            paths = [arguments[k] for k in PATH_ARGUMENTS if k in arguments]
            if not paths:
                return deny("writes_inside_workdir", "no path argument")
            if not all(isinstance(p, str) and p and "\x00" not in p for p in paths):
                return deny("writes_inside_workdir", "a path argument is not a valid path")
            if not all(inside(p, workdir) for p in paths):
                return deny("writes_inside_workdir", f"writing outside {workdir} is not allowed")
            return allow("writes_inside_workdir", f"inside {workdir}")

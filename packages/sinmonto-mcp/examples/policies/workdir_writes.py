"""Example policy: file writes stay inside a working directory.

Written for a filesystem MCP server whose tools are named like those of the
reference filesystem server (read_file, write_file, edit_file, move_file...).
Adapt the tool names to your server: an unlisted tool falls to the default
verdict (DENY unless configured otherwise).

Configuration:

    [policy]
    path = "workdir_writes.py"

    [policy.settings]
    workdir = "/home/me/project"
"""

import os

from sinmonto import Field, rule

from sinmonto_mcp import allow, deny

READ_ONLY = (
    "read_file", "read_text_file", "read_media_file", "read_multiple_files",
    "list_directory", "list_directory_with_sizes", "directory_tree", "search_files",
    "get_file_info", "list_allowed_directories",
)
WRITES = ("write_file", "edit_file", "create_directory", "move_file")
PATH_ARGUMENTS = ("path", "source", "destination")


def inside(path, root):
    """True if ``path`` (relative to ``root`` if not absolute) stays inside
    ``root`` once ``..`` and symbolic links are resolved."""
    root = os.path.realpath(root)
    target = os.path.realpath(os.path.join(root, os.path.expanduser(str(path))))
    return target == root or target.startswith(root + os.sep)


def register(engine, settings):
    workdir = settings["workdir"]

    @rule(name="read_only_tools", priority=10, condition=Field("tool").in_(READ_ONLY),
          engine=engine)
    def read_only_tools(ctx, fact):
        return allow("read_only_tools", "read-only tool")

    @rule(name="writes_inside_workdir", priority=100, condition=Field("tool").in_(WRITES),
          engine=engine)
    def writes_inside_workdir(ctx, fact):
        arguments = fact.payload["arguments"]
        paths = [arguments[k] for k in PATH_ARGUMENTS if arguments.get(k) is not None]
        if not paths:
            return deny("writes_inside_workdir", "no path argument")
        if any(not inside(p, workdir) for p in paths):
            return deny("writes_inside_workdir", f"writing outside {workdir} is not allowed")
        return allow("writes_inside_workdir", f"inside {workdir}")

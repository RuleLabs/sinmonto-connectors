# sinmonto-mcp

*[Version française](./README.fr.md)*

A policy guard for the tool calls of AI agents over the Model Context
Protocol (MCP), built on the [sinmonto](https://github.com/RuleLabs/sinmonto)
decision engine. **The rule decides, the guard executes.**

```text
MCP client  <--stdio-->  sinmonto-mcp  <--stdio-->  upstream MCP server(s)
(agent host)             policy + audit             (filesystem, shell, HTTP...)
```

The guard exposes the tools of one or more upstream MCP servers. Every
`tools/call` becomes a sinmonto `Fact` and `Signal`; your policy, a Python
file of sinmonto rules, returns `ALLOW`, `DENY` or `REQUIRE_APPROVAL`
effects; the guard forwards the call, refuses it with an explanation taken
from the decision trace, or asks a human. Each decision is written to an
audit log, with its full trace.

Status: 0.1.0, alpha. Python 3.11+. Depends on `sinmonto` and the official
MCP Python SDK (`mcp>=2.1.0,<3`). Transport: stdio.

**Read the [threat model](#threat-model) first: this is a policy layer, not
a sandbox.**

## Install

```bash
pip install sinmonto-mcp            # in-memory session state
pip install "sinmonto-mcp[sqlite]"  # session state that survives restarts
```

## Five-minute setup

**1. Write a policy** (`policy.py`). It is ordinary Python: a `register`
function that adds sinmonto rules to the engine the guard gives it.

```python
from sinmonto import Field, rule
from sinmonto_mcp import allow, deny, require_approval

def register(engine, settings):
    workdir = settings["workdir"]

    @rule(name="read_only", priority=10, engine=engine,
          condition=Field("tool").in_(("read_file", "list_directory")))
    def read_only(ctx, fact):
        return allow("read_only", "read-only tool")

    @rule(name="writes_in_workdir", priority=100, engine=engine,
          condition=Field("tool") == "write_file")
    def writes_in_workdir(ctx, fact):
        path = str(fact.payload["arguments"].get("path", ""))
        if path.startswith(workdir + "/"):
            return allow("writes_in_workdir", f"inside {workdir}")
        return deny("writes_in_workdir", f"writing outside {workdir} is not allowed")

    @rule(name="commands", priority=50, engine=engine,
          condition=Field("tool") == "run_command")
    def commands(ctx, fact):
        return require_approval("commands", "shell commands need a human")
```

Anything no rule decides falls to the default verdict, `DENY` unless you
configure another one.

**2. Write the configuration** (`guard.toml`), next to the policy:

```toml
[policy]
path = "policy.py"

[policy.settings]
workdir = "/home/me/project"

[audit]
path = "audit.jsonl"

[[upstream]]
name = "filesystem"
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "/home/me/project"]
```

A commented example with every option: [`examples/guard.toml`](examples/guard.toml).

**3. Check it.** This loads the policy, starts the upstream servers and lists
the tools the client will see, then exits:

```bash
sinmonto-mcp --config /home/me/guard/guard.toml --check
```

**4. Point your MCP client at the guard** instead of the upstream server.

*Claude Code:*

```bash
claude mcp add guarded-filesystem -- sinmonto-mcp --config /home/me/guard/guard.toml
claude mcp list   # should report the server as connected
```

*Claude Desktop* (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "guarded-filesystem": {
      "command": "sinmonto-mcp",
      "args": ["--config", "/home/me/guard/guard.toml"]
    }
  }
}
```

*Any other MCP client* (Cursor, your own agent...): declare a stdio server
whose command is `sinmonto-mcp` with the arguments
`--config /absolute/path/guard.toml`. Use absolute paths: clients start
servers from a directory you do not control. If the client cannot find
`sinmonto-mcp`, give the full path of the executable (for example the one in
your virtual environment's `bin/`).

*With uv, without installing first:* use `uvx` as the command and
`["sinmonto-mcp", "--config", "/absolute/path/guard.toml"]` as the
arguments (`uvx --from "sinmonto-mcp[sqlite]" sinmonto-mcp ...` for the
SQLite session state). uv downloads the guard and its dependencies into a
cached environment on first start.

What was tested: the guard with a scripted client of the official MCP SDK,
over stdio, in both protocol eras (see [Tests](#tests)); and Claude Code CLI
2.1.337, where `claude mcp add` then `claude mcp list` reports the guard as
connected. The Claude Desktop and Cursor snippets follow the configuration
format those clients document; they were not run in these tests.

## Writing a policy

### The facts your rules see

For each call, the fact (`fact.fact_type == "mcp.tool_call"`) has this
payload:

| Field | Value |
|---|---|
| `tool` | tool name as the client sees it (with the upstream's `prefix`, if any) |
| `upstream` | name of the upstream server in the configuration |
| `upstream_tool` | tool name on the upstream server |
| `arguments` | the call's arguments (a mapping) |
| `arg.<name>` | each top-level argument, also as its own field |
| `session` | the configured `[session] entity_id` |
| `client` | the name the MCP client declared, or `None` |

`Field()` reads the first level of the payload, so use `Field("arg.path")`
rather than looking inside `arguments` when you can: the condition then
appears in the trace and in the refusal message. Rule actions can read
anything in `fact.payload`.

### Verdicts

`allow(rule_id, reason)`, `deny(rule_id, reason)` and
`require_approval(rule_id, reason)` return sinmonto `Effect` objects of type
`ALLOW`, `DENY` and `REQUIRE_APPROVAL`. When several rules match, the
strongest verdict wins: **`DENY` > `REQUIRE_APPROVAL` > `ALLOW`**. Other
effect types are written to the audit log and do not change the verdict.

The guard fails closed:

- no verdict effect: the configured `default_verdict` (`deny` if absent);
- a rule raises, or the decision has errors: `DENY`, even if another rule
  allowed the call;
- the engine raises (including `StaleContextError` when two guards share a
  state file and a session; no automatic retry): `DENY`;
- the audit line cannot be written: `DENY`;
- the policy cannot be loaded or compiled, or the configuration is invalid:
  the guard does not start (exit code 1 or 2, message on stderr, and a
  `startup_failed` line in the audit log when it can be written).

A refusal reaches the client as a tool result with `isError: true` and a
text such as:

```text
sinmonto-mcp denied the call to tool 'write_file':
- writes_in_workdir: writing outside /home/me/project is not allowed (condition: tool eq 'write_file')
```

### Session state

The guard keeps one sinmonto context per session (`[session] entity_id`).
After each decision it submits the final verdict to your policy as a second
fact (`fact.fact_type == "mcp.verdict"`) with the fields `verdict`,
`source` (`rule`, `default` or `error`), `called_tool`, `called_upstream`
and `call_id`. Rules can answer it with context deltas, for example to count
denials and suspend the session; see
[`examples/policies/suspend_after_denials.py`](examples/policies/suspend_after_denials.py).
Write conditions that tell the two kinds apart: `Field("tool")` exists only
in tool-call facts, `Field("verdict")` only in verdict facts. A rule without
a condition sees both.

With `[state] backend = "memory"` (default) the state lives as long as the
guard process. With `backend = "sqlite"` it is kept in a file by
`sinmonto-sqlite` and survives restarts.

The policy is compiled once at startup: changing it means restarting the
guard. The configuration table `[policy.settings]` is passed to
`register(engine, settings)`, so one policy file can serve several setups.

### Example policies

In [`examples/policies/`](examples/policies/), each tested:

- `workdir_writes.py`: file writes only inside a working directory (paths
  resolved, `..` and symbolic links included);
- `destructive_commands.py`: refuses or asks approval for destructive shell
  commands (`rm -rf /`, `git push --force`, `DROP TABLE`, `terraform
  destroy`...). Pattern matching is a heuristic, not a sandbox;
- `outbound_data.py`: network tools may only reach allowed hosts;
- `suspend_after_denials.py`: suspends a session after N denials.

## Human approval

`REQUIRE_APPROVAL` uses MCP elicitation (form mode): the user sees which
tool, which server, the policy's reasons and the arguments, and answers
yes or no. Only an explicit `approve: true` lets the call through, once.
Declining, cancelling, a malformed answer or no answer within
`[approval] timeout_seconds` (default 120) refuses the call.

- Clients on the initialize handshake (protocol up to 2025-11-25) receive an
  `elicitation/create` request.
- Clients on protocol 2026-07-28 receive an `input_required` result and
  retry the call with the answer. The request state is a random token; the
  pending decision stays in the guard, bound to that tool and those
  arguments, usable once, until the timeout. A forged or replayed token is
  refused.
- A client that did not declare the elicitation capability gets a refusal
  that says so.

Whether a given client supports elicitation depends on that client; this
guard was tested with the SDK's scripted client in both eras.

## Audit log

`[audit] path` is required. Each decision is one JSON line: time, session,
client, tool, upstream, final verdict, the policy's verdict, source, reasons,
effects, approval outcome, the full decision trace (every condition, true or
false) and the trace of the verdict event. Approval requests in the
2026-07-28 flow add an `approval_requested` line.

With `redact_arguments = true` (default), argument values are replaced with
`"<redacted>"`, in the `arguments` field and in the trace (the values read
for `arg.*` and `arguments` conditions). Not redacted: the reasons your rules
write, and the text of an error raised by a rule. With
`redact_arguments = false`, the log may contain secrets passed as arguments.

The file is created with permissions `0600`. Its size is bounded by a
retention policy on the number and on the age of the records:

- **count**: when `audit.jsonl` holds `max_records` records (default
  10,000), it becomes `audit.jsonl.1`, replacing the previous archive, and a
  new file starts. At most `2 × max_records` records are on disk;
- **age**: records older than `max_age_days` (default 30) are removed from
  both files. The age is measured with the guard's clock, the one injected
  into the engine. The sweep runs at the first write after startup, then at
  most every hour (or a tenth of `max_age_days` if that is shorter), at a
  write: an expired record can stay up to that long after it expires, and
  while the guard is stopped.

Older decisions are deleted: to keep them longer, copy the files elsewhere
before they rotate. Use one guard process per audit file.

## Configuration reference

| Key | Default | Meaning |
|---|---|---|
| `[policy] path` | required | policy file |
| `[policy] default_verdict` | `"deny"` | verdict when no rule decides: `deny`, `allow`, `require_approval` |
| `[policy.settings]` | `{}` | passed to `register(engine, settings)` |
| `[session] entity_id` | `"default"` | entity of the session state |
| `[state] backend` | `"memory"` | `memory` or `sqlite` |
| `[state] path` | | state file, required with `sqlite` |
| `[state] namespace` | `""` | sinmonto-sqlite namespace |
| `[audit] path` | required | audit log (JSON Lines) |
| `[audit] redact_arguments` | `true` | hide argument values in the log |
| `[audit] max_records` | `10000` | records per file before rotation (one archive kept) |
| `[audit] max_age_days` | `30` | records older than this are removed |
| `[approval] timeout_seconds` | `120` | wait for a human answer |
| `[[upstream]] name` | required | `[A-Za-z0-9_-]`, unique |
| `[[upstream]] command`, `args` | required, `[]` | how to start the server (stdio) |
| `[[upstream]] env` | `{}` | variables added to a minimal environment (`PATH`, `HOME`...) |
| `[[upstream]] cwd` | | working directory of the server |
| `[[upstream]] prefix` | `""` | prefix of the exposed tool names |

Unknown keys are errors. Relative paths are resolved against the directory
of the configuration file. Two upstreams exposing the same tool name without
distinct prefixes stop the guard at startup.

## Threat model

- **A policy layer, not a sandbox.** An allowed call runs with every right
  of the upstream server. Run upstream servers with the least privileges
  they need.
- **The guard only sees what goes through it.** An agent that has another
  way to act (a shell, another MCP server, the client's built-in tools) is
  not controlled by this guard.
- **Upstream tool descriptions and schemas are untrusted.** They are relayed
  to the client as they are, never interpreted by the guard and never copied
  into refusal messages. A malicious description can still influence the
  agent: the guard decides on calls, not on what the agent reads.
- **Arguments are controlled by the agent**, so possibly by a prompt
  injection. A policy must treat them as hostile: normalize paths, parse
  URLs, do not trust a field because of its name. The approval prompt shows
  them to the human as untrusted text.
- **The policy is code** run with the guard's rights: load policies from
  trusted sources only.
- **The audit log can hold sensitive data** when `redact_arguments` is off,
  and always holds tool names, reasons and traces. Protect it.
- **Pattern-based rules can be bypassed** (encodings, scripts, aliases).
  Prefer allow-lists of known-safe tools and arguments over deny-lists.

## Limits of 0.1

- Tools only: upstream resources and prompts are not relayed.
- The tool list is read once at startup (`tools/list_changed` is not
  followed).
- Sampling, elicitation and roots requests from upstream servers are not
  relayed to the client (the guard's client side declares none of them).
- One session entity per guard process; stdio transport only.
- An approval is valid for one call; it is not remembered.

## Tests

- Verdict resolution, configuration validation, redaction, clock, startup
  errors, audit log retention (count and age), every example policy.
- A real MCP exchange over stdio: a scripted client of the official SDK
  starts the guard, which starts a fake upstream server. Covered: allowed
  call forwarded, denied call explained and never forwarded, unknown tool,
  upstream failure, rule error and default verdict (fail closed), unwritable
  audit log, approval accepted, refused, declined, cancelled, timed out and
  unsupported, forged request state, audit content and redaction, state kept
  between calls and, with SQLite, across restarts, startup failures, tool
  name collisions and prefixes. Both protocol eras (2025-11-25 and
  2026-07-28) are exercised.

## Project

- License: Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs and questions: GitHub issues. Code contributions are not accepted.
- Security: see [`SECURITY.md`](SECURITY.md).
- "sinmonto" is the name of the project; the license does not grant the use
  of the name.

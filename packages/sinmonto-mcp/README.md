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
`tools/call` becomes a sinmonto `Fact` and `Signal`, typed by the input schema
the upstream server published; your policy, a Python file of sinmonto rules,
returns `ALLOW`, `DENY` or `REQUIRE_APPROVAL` effects; the guard forwards the
call, refuses it with an explanation taken from the decision trace, or asks a
human. Each decision is written to a hash-chained audit log, with its full
trace.

Status: 0.2.0, alpha. Python 3.11+. Depends on `sinmonto` 0.2 and the
official MCP Python SDK (`mcp>=2.1.0,<3`). Transport: stdio.

**Read the [threat model](#threat-model) first: this is a policy layer, not
a sandbox.**

## Install

```bash
pip install sinmonto-mcp            # in-memory session state
pip install "sinmonto-mcp[sqlite]"  # session state that survives restarts
```

## Five-minute setup

**1. Write a policy** (`policy.py`). It is ordinary Python: a `register`
function that adds sinmonto rules to the engine the guard gives it. Each
rule says which tools it is for (`on=calls(...)`).

```python
import os

from sinmonto_mcp import allow_rule, approval_rule, calls, deny_rule


def inside(path, root):
    """True if path stays inside root once '..' and symbolic links are resolved."""
    target = os.path.realpath(os.path.join(root, path))
    return os.path.commonpath([root, target]) == root


def register(engine, settings):
    workdir = os.path.realpath(settings["workdir"])

    @allow_rule(on=calls("read_text_file", "list_directory"), engine=engine)
    def read_only(ctx, fact):
        return "read-only tool"

    @allow_rule(on=calls("write_file", "edit_file"), engine=engine)
    def writes(ctx, fact):
        return "file write"

    @deny_rule(on=calls("write_file", "edit_file"), engine=engine)
    def writes_outside_workdir(ctx, fact):
        if not inside(fact.payload["arg.path"], workdir):
            return f"writing outside {workdir} is not allowed"
        return None

    @approval_rule(on=calls("move_file"), engine=engine)
    def moves(ctx, fact):
        return "moving files needs a human"
```

A `DENY` wins over an `ALLOW`, so `writes` allows every write and
`writes_outside_workdir` refuses those outside the working directory.
Anything no rule decides falls to the default verdict, `DENY` unless you
configure another one. A complete version of this policy (`~`, arguments of
any type, `move_file`):
[`examples/policies/workdir_writes.py`](examples/policies/workdir_writes.py).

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
cwd = "/home/me/project"
```

A commented example with every option: [`examples/guard.toml`](examples/guard.toml).

**3. Check it.** This starts the upstream servers, compiles the policy
against the tools they expose, lists those tools and the rules that can be
undecidable, then exits:

```bash
sinmonto-mcp --config /home/me/guard/guard.toml --check
```

A rule scoped to a tool no server exposes stops the guard here, with the
names it knows: a typo cannot silently disable a rule.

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
2.1.346, where `claude mcp add` then `claude mcp list` reports the guard as
connected. The Claude Desktop and Cursor snippets follow the configuration
format those clients document; they were not run in these tests.

## Writing a policy

### The facts your rules see

A call to the tool `t` is a fact of type `calls("t")` (the text
`"mcp.tool_call/t"`), sent with a signal of type `TOOL_CALL`. Its payload:

| Field | Value |
|---|---|
| `tool` | tool name as the client sees it (with the upstream's `prefix`, if any) |
| `upstream` | name of the upstream server in the configuration |
| `upstream_tool` | tool name on the upstream server |
| `arguments` | the call's arguments (a mapping) |
| `arg.<name>` | each top-level argument, also as its own field |
| `session` | the configured `[session] entity_id` |
| `client` | the name the MCP client declared, or `None` |

`Field()` reads the first level of the payload, so use `Field("arg.amount")`
rather than looking inside `arguments` when you can: the condition is then
checked when the policy is compiled, and it appears in the trace and in the
refusal message. Rule actions can read anything in `fact.payload`.

### Arguments are typed before any rule runs

When it starts, the guard reads the input schema each upstream server
publishes for each tool, and turns it into a sinmonto fact schema:

- each property `p` becomes the field `arg.p`, with the type its JSON Schema
  `type` gives (`string`, `number`, `integer`, `boolean`, `null`, `array`,
  `object`, or a list of them; `enum` and `const` values are checked too).
  A property without a `type` accepts any value;
- a property listed in `required` must be present;
- an argument the schema does not declare is refused, unless the schema
  allows it (`additionalProperties` true or a schema, `patternProperties`).
  The schema the guard shows the client says `additionalProperties: false`
  when the upstream's schema said nothing, so a well-behaved agent does not
  send such arguments.

A call whose arguments break the schema is refused before any rule runs,
with a message that names the argument. The consequence for your rules:
with `"amount": {"type": "number"}` in the schema, `Field("arg.amount") > 1000`
never meets `"5000"` as text, `null`, a boolean or `NaN`: such calls are
refused, never compared.

The guard checks types, not every JSON Schema keyword: formats, patterns,
lengths and bounds stay the upstream server's to check, and your rules'.

### Scopes

Each rule says which facts it is for, and the guard checks at startup that
it can run and can read its fields:

- `on=calls("write_file", "edit_file")`: the calls to these tools. The core
  checks the conditions against the tools' fact schemas when the policy is
  compiled (a field that does not exist, or a condition that can never be
  true or never be false, is an error);
- `on_signal=TOOL_CALL`: every tool call. Its conditions can only read the
  fields every call has (`tool`, `upstream`, `upstream_tool`, `arguments`,
  `session`, `client`);
- `on=VERDICT`: the verdict events (see [Session state](#session-state)).

The guard refuses to start if a rule is scoped to a tool no server exposes,
to a type it never produces, if its `on=` and `on_signal=` select nothing,
or if it reads a field some of the facts it sees do not have: such a rule
would never run, or would be undecidable on those facts.

A policy written for several possible servers can intersect its tool names
with those exposed: `exposed_tools(engine)` returns them, so
`on=calls(sorted(READ_ONLY & exposed_tools(engine)))` keeps the names the
server has (skip the rule when the intersection is empty).

### Verdicts

For a rule with one verdict, use a decorator: `@allow_rule`, `@deny_rule` or
`@approval_rule` take the arguments of sinmonto's `@rule` (`on`,
`on_signal`, `condition`, `priority`, `engine`...); the function returns the
reason (a string) to emit the verdict, or `None` to emit nothing. The
decorator declares what the rule can do (`emits` its verdict, `writes=()`,
`derives=False`, unless you give them).

For a rule with several verdicts, use sinmonto's `@rule` with the effect
helpers `allow(rule_id, reason)`, `deny(rule_id, reason)` and
`require_approval(rule_id, reason)`, and declare
`emits=(ALLOW, DENY, ...)`.

When several rules match, the strongest verdict wins:
**`DENY` > `REQUIRE_APPROVAL` > `ALLOW`**. Other effect types are written
to the audit log and do not change the verdict.

### Undecidable conditions

sinmonto conditions have three values: TRUE, FALSE and UNKNOWN. A condition
is UNKNOWN when it cannot be decided: an optional argument is absent, or two
values cannot be compared (a text with a number, in an argument the schema
does not type; `NaN`). The guard refuses a call when one of its rules is
UNKNOWN, with a message that names the condition and the reason, except for
a rule declared as only able to allow (`@allow_rule` without `writes` or
`derives`): it is then treated as not triggered, since it could only have
added an authorization.

To read an optional argument, say what its absence means:
`Field("arg.recursive").exists() & (Field("arg.recursive") == True)` is
FALSE when the argument is absent. `--check` lists the rules that can be
UNKNOWN.

### When the guard refuses

The guard fails closed: the call is refused when

- no rule gives a verdict and `default_verdict` is `deny` (the default);
- a rule raises, or a derived signal goes beyond the engine's depth, even if
  another rule allowed the call;
- a rule that could do more than allow is UNKNOWN;
- the arguments break the tool's input schema, or exceed a
  [limit](#limits);
- the tool is not exposed by any upstream server;
- the engine raises (including `StaleContextError` when two guards share a
  state file and a session; there is no automatic retry);
- the verdict event fails (see [Session state](#session-state));
- the audit line cannot be written.

If the policy cannot be loaded or compiled, or the configuration is invalid,
the guard does not start (exit code 1 or 2, message on stderr, and a
`startup_failed` line in the audit log when it can be written).

A refusal reaches the client as a tool result with `isError: true` and a
text such as:

```text
sinmonto-mcp denied the call to tool 'write_file':
- writes_outside_workdir: writing outside /home/me/project is not allowed
```

The client sees the reasons your rules write and the conditions that
matched. When a rule raises, it sees only the type of the exception: its
message can quote the arguments or the policy's settings, and goes to the
audit log.

### Session state

The guard keeps one sinmonto context per session (`[session] entity_id`).
After each decision it submits the final verdict to your policy: a fact and
a signal of type `VERDICT` (`"mcp.verdict"`), with the fields `verdict`
(`ALLOW` or `DENY`), `source` (`rule`, `default`, `error`, `unknown`,
`schema`, `limit`, `guard` or `approval`), `called_tool`,
`called_upstream` and `call_id`. Every refusal reaches it, whatever its
cause. Rules scoped with `on=VERDICT` can answer it with context deltas, for
example to count denials and suspend the session; see
[`examples/policies/suspend_after_denials.py`](examples/policies/suspend_after_denials.py).

A verdict event that fails (a rule raises), or where a rule that could
change the state is UNKNOWN, refuses the call: the state would otherwise be
wrong. Declare `writes=()` and `derives=False` on a rule that only reads.

**Concurrent calls are decided one after the other.** The evaluation of a
call and the verdict event that records its outcome happen under one lock,
so each call sees the state left by the calls decided before it: if a policy
allows 7 payments per session and 40 arrive at once, exactly 7 pass. A call
that waits for a human approval releases the lock while the human answers;
if the state changed meanwhile, the call is decided again before the answer
is applied. A human refusal always wins.

With `[state] backend = "memory"` (default) the state lives as long as the
guard process. With `backend = "sqlite"` it is kept in a file by
`sinmonto-sqlite` and survives restarts.

The policy is compiled once at startup: changing it means restarting the
guard. The configuration table `[policy.settings]` is passed to
`register(engine, settings)` (as a private copy), so one policy file can
serve several setups.

The guard builds the engine itself: a policy file that defines
`FACT_SCHEMAS` or `ENGINE_CONFIG` (declarations that `sinmonto-cli`
reads) is refused at startup instead of being ignored. The fact schemas
come from the input schemas of the servers' tools.

### Example policies

In [`examples/policies/`](examples/policies/), each tested:

- `workdir_writes.py`: file writes only inside a working directory (`..`,
  `~` and symbolic links resolved; arguments of any type checked);
- `destructive_commands.py`: refuses or asks approval for destructive shell
  commands (`rm -rf /`, `git push --force`, `DROP TABLE`, `terraform
  destroy`...); every other command needs an approval unless you choose
  otherwise. Pattern matching is a heuristic, not a sandbox;
- `outbound_data.py`: network tools may only reach allowed hosts; URLs that
  two parsers could read differently are refused;
- `suspend_after_denials.py`: suspends a session after N denials.

## Upstream tools

The guard reads the tools of each upstream server once, at startup, and
enforces what it read: the list of tools and their input schemas. A server
that changes its tools while the guard runs (`tools/list_changed`) is not
followed: a new tool is not exposed, and a new argument is refused as
undeclared, until the guard restarts. Restart the guard after updating an
upstream server: the policy is then compiled against the new schemas, and a
rule that no longer fits stops the guard at startup instead of failing on a
call.

## Limits

Before any rule runs, the arguments of a call are measured:

- `[limits] max_argument_bytes` (default 1,048,576): size of the arguments
  in compact UTF-8 JSON;
- `[limits] max_argument_nodes` (default 10,000): number of JSON values
  (objects, arrays and scalars);
- the bounds of sinmonto values: at most 99 levels of nested objects and
  arrays, counting the arguments object, and integers of at most 2,000 bits.

A call beyond a limit is refused and recorded without its arguments (the
audit line would otherwise be as large as they are).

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
  pending decision stays in the guard, bound to that tool and those exact
  arguments, usable once, until the timeout. A forged or replayed token is
  refused; a retry with other arguments is refused, and so is the call that
  asked for the approval.
- A client that did not declare the elicitation capability gets a refusal
  that says so.
- An approval still waiting when the guard stops is concluded as not
  approved: every call gets its final audit line.

Whether a given client supports elicitation depends on that client; this
guard was tested with the SDK's scripted client in both eras.

## Audit log

`[audit] path` is required. Each decision is one JSON line: time, session,
client, tool, upstream, final verdict, the policy's verdict and source,
reasons, effects, approval outcome (with the reasons the approval was asked
for), the full decision trace (every condition, true, false or unknown) and
the trace of the verdict event. Approval requests in the 2026-07-28 flow add
an `approval_requested` line.

**Hash chain.** Each line carries `prev`, the SHA-256 of the previous line
(64 zeros for the first line of a log), and the guard stamps each line with
its clock (`time`, and `timestamp` in exact seconds), never going backwards.
Check a log with:

```bash
sinmonto-mcp verify-audit /home/me/guard/audit.jsonl
```

It reads the archive then the current file, reports every broken link, and
prints the digest of the last line (`head`). Exit status: 0 if the chain is
intact, 1 if not, 2 if there is no log. The chain detects a line changed,
removed, inserted or moved; it does not detect a log rewritten whole by
someone who can write the file: copy the `head` digest elsewhere (a ticket,
another machine) to detect that. When the oldest lines are removed by the
retention policy, the remaining chain stays intact, and `verify-audit` shows
the digest it starts from. A line cut by a crash is ended when the guard
restarts, reported by `verify-audit`, and the chain goes on after it.

**Durability.** With `[audit] fsync = "always"` (default), each line is on
disk before the call goes on. `"never"` leaves it to the operating system:
faster, but the last lines can be lost in a power failure.

**Redaction.** With `redact_arguments = true` (default), argument values are
replaced with `"<redacted>"` in the `arguments` field and in the traces (the
values read for `arg.*` and `arguments` conditions), and so is the message
of an exception raised by a rule (its type is kept). The text your rules
write themselves (reasons, effect payloads) is recorded as it is: do not put
secret argument values in it. With `redact_arguments = false`, the log may
contain secrets passed as arguments.

**Retention.** The file is created with permissions `0600`. Its size is
bounded by the number and the age of the records:

- **count**: when `audit.jsonl` holds `max_records` records (default
  10,000), it becomes `audit.jsonl.1`, replacing the previous archive, and a
  new file starts. At most `2 × max_records` records are on disk;
- **age**: records older than `max_age_days` (default 30) are removed from
  both files; ages are computed exactly, on the stamps. The sweep runs at the
  first write after startup, then at most every hour (or a tenth of
  `max_age_days` if that is shorter), at a write: an expired record can stay
  up to that long after it expires, and while the guard is stopped.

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
| `[audit] path` | required | audit log (JSON Lines, hash-chained) |
| `[audit] redact_arguments` | `true` | hide argument values in the log |
| `[audit] max_records` | `10000` | records per file before rotation (one archive kept) |
| `[audit] max_age_days` | `30` | records older than this are removed |
| `[audit] fsync` | `"always"` | `always`: each line on disk before the call goes on; `never` |
| `[limits] max_argument_bytes` | `1048576` | size of the arguments of one call, in JSON |
| `[limits] max_argument_nodes` | `10000` | JSON values in the arguments of one call |
| `[approval] timeout_seconds` | `120` | wait for a human answer (finite, > 0) |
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
- **Upstream tool descriptions are untrusted.** They are relayed to the
  client as they are, never interpreted by the guard and never copied into
  refusal messages. A malicious description can still influence the agent:
  the guard decides on calls, not on what the agent reads. The input schemas
  are read to type the arguments, and the guard enforces them; a server
  that lies about its schema only restricts what reaches it.
- **Arguments are controlled by the agent**, so possibly by a prompt
  injection. A policy must treat them as hostile: resolve paths, parse URLs
  strictly, do not trust a field because of its name. The approval prompt
  shows them to the human as untrusted text.
- **A decision is taken when the call arrives.** A rule that checks the
  file system (a path, a symbolic link) sees it at that moment; what changes
  between the decision and the upstream's action is not seen. Keep the
  upstream server's own restrictions as a second barrier.
- **The policy is code** run with the guard's rights: load policies from
  trusted sources only.
- **The audit log can hold sensitive data** when `redact_arguments` is off,
  and always holds tool names, reasons and traces. Protect it.
- **Pattern-based rules can be bypassed** (encodings, scripts, aliases).
  Prefer allow-lists of known-safe tools and arguments over deny-lists.

## What 0.2 does not do

- Tools only: upstream resources and prompts are not relayed.
- The tools are read once at startup (see [Upstream tools](#upstream-tools)).
- Sampling, elicitation and roots requests from upstream servers are not
  relayed to the client (the guard's client side declares none of them).
- One session entity per guard process; stdio transport only.
- An approval is valid for one call; it is not remembered.

## Upgrading from 0.1

- **Scope your rules.** In 0.1 every rule saw every fact. In 0.2 a rule
  without `on=` or `on_signal=` sees the tool calls and the verdict events,
  and the guard refuses to start if it reads a field one of them lacks
  (`Field("tool")` on a verdict event). Replace `condition=Field("tool") ==
  "write_file"` with `on=calls("write_file")`, and scope the rules that
  answer verdict events with `on=VERDICT`.
- **A missing field is UNKNOWN**, no longer false, and the guard refuses a
  call when a rule that could do more than allow is UNKNOWN. Use
  `.exists()` for optional arguments.
- **Arguments follow the tools' input schemas.** A call whose arguments
  break the schema, or carry an undeclared argument, is now refused before
  any rule runs.
- **New verdict sources** (`unknown`, `schema`, `limit`, `guard`,
  `approval`) reach the verdict event; a policy that counts denials sees
  all of them.
- **Audit lines** gain `prev` and `timestamp`; refused oversized calls have
  `arguments_omitted`. Logs written by 0.1 are kept: `verify-audit` counts
  their lines apart, before the chain.
- **Configuration**: new keys `[audit] fsync` and `[limits]`;
  `timeout_seconds` must be finite.
- **Example `destructive_commands.py`**: commands no pattern recognizes now
  need an approval by default (`other_commands = "allow"` restores 0.1).

## Tests

- Verdict resolution, undecidable rules, typing of the arguments by the
  input schemas (text, null, missing and `NaN` amounts), limits at the exact
  bounds of sinmonto values, scope checks at startup, the verdict event,
  approvals and their re-check, concurrent calls (40 calls, a budget of 7:
  exactly 7 pass), redaction, configuration validation, every example
  policy.
- Audit log: chain, detection of a changed, removed, inserted or moved line,
  recovery after a cut line, lines of 0.1, exact stamps and ages, retention
  by count and age, file permissions, `fsync`, `verify-audit`.
- A real MCP exchange over stdio: a scripted client of the official SDK
  starts the guard, which starts a fake upstream server. Covered: allowed
  call forwarded, denied call explained and never forwarded, schema and size
  refusals, unknown tool, upstream failure, rule error and default verdict
  (fail closed), unwritable audit log, approval accepted, refused, declined,
  cancelled, timed out and unsupported, forged request state, a retry with
  other arguments, an approval pending when the guard stops, audit content,
  chain and redaction, state kept between calls and, with SQLite, across
  restarts, startup failures, rules scoped to missing tools, tool name
  collisions and prefixes. Both protocol eras (2025-11-25 and 2026-07-28)
  are exercised.

## Project

- License: Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs and questions: GitHub issues. Code contributions are not accepted.
- Security: see [`SECURITY.md`](SECURITY.md).
- "sinmonto" is the name of the project; the license does not grant the use
  of the name.

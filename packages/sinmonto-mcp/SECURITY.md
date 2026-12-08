# sinmonto-mcp: threat model and security policy

To report a vulnerability, use GitHub's private vulnerability reporting on
the repository (**Security** tab, **Report a vulnerability**); see the
repository's [`SECURITY.md`](../../SECURITY.md). Do not report it in a public
issue.

## What the guard does

sinmonto-mcp sits between an MCP client and upstream MCP servers, over stdio.
For every `tools/call` it evaluates the user's sinmonto policy and executes
the verdict: forward (`ALLOW`), refuse (`DENY`) or ask a human through MCP
elicitation (`REQUIRE_APPROVAL`). It fails closed: no deciding rule, a rule
error, an engine error, an unwritable audit log or an unanswered approval
all refuse the call.

## What it does not do

- **It is not a sandbox.** An allowed call runs with every right of the
  upstream server. Give upstream servers the least privileges they need
  (restricted directories, read-only tokens, containers).
- **It only sees the calls that go through it.** An agent with another way
  to act (a shell, another MCP server, the client's built-in tools) is not
  controlled.
- **It does not inspect results.** What an upstream server returns is
  relayed to the client as it is.
- **It does not relay** upstream resources, prompts, sampling, elicitation
  or roots requests in 0.1.

## Untrusted inputs

- **Upstream tool descriptions and schemas** are untrusted. They are relayed
  without interpretation and never copied into refusal messages, but they
  can still influence the agent that reads them.
- **Arguments** come from the agent, so possibly from a prompt injection.
  Policies must treat them as hostile: resolve paths (`..`, symbolic links),
  parse URLs, prefer allow-lists. Pattern-based deny rules can be bypassed.
- **The approval prompt** shows the arguments as sent by the agent; the
  human must read them as untrusted text.
- **The `input_required` request state** (MCP 2026-07-28) is treated as
  attacker-controlled: it is a random token, and the pending decision stays
  in the guard, bound to the tool and arguments, single use, with an expiry.

## Trusted inputs

- **The policy file** is Python code run with the guard's rights. Load
  policies from trusted sources only.
- **The configuration file** chooses the upstream commands and their
  environment. Protect it like a script.

## Data handled

- **The audit log** holds tool names, reasons, traces and, unless
  `redact_arguments = true` (the default), argument values. Even with
  redaction, reasons written by rules and error texts are kept as they are.
  The file is created with mode `0600`. It is bounded by count (default
  10,000 records per file, one archive) and by age (default 30 days):
  older records are deleted, so copy them elsewhere if you must keep them.
- **The state store** (memory, or a SQLite file with `sinmonto-sqlite`) holds
  what the policy's rules put in the session context.

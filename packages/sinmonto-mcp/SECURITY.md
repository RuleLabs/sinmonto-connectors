# sinmonto-mcp: threat model and security policy

To report a vulnerability, use GitHub's private vulnerability reporting on
the repository (**Security** tab, **Report a vulnerability**); see the
repository's [`SECURITY.md`](../../SECURITY.md). Do not report it in a public
issue.

## What the guard does

sinmonto-mcp sits between an MCP client and upstream MCP servers, over stdio.
For every `tools/call` it checks the arguments against the input schema the
upstream server published and against size limits, evaluates the user's
sinmonto policy, and executes the verdict: forward (`ALLOW`), refuse
(`DENY`) or ask a human through MCP elicitation (`REQUIRE_APPROVAL`).

It fails closed: no deciding rule (with the default verdict), a rule error,
an undecidable rule that could do more than allow, arguments that break the
schema or a limit, an engine error, a failing verdict event, an unwritable
audit log or an unanswered approval all refuse the call. A policy where a
rule could never run, or would read a field its facts lack, stops the guard
at startup.

The calls of a session are decided one after the other: each call sees the
state left by the calls decided before it, so a budget or a counter kept in
the session state cannot be overrun by concurrent calls.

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
  or roots requests.
- **It enforces the tools read at startup.** A tool or an argument an
  upstream server adds while the guard runs is refused until the guard
  restarts.

## Untrusted inputs

- **Upstream tool descriptions** are untrusted. They are relayed without
  interpretation and never copied into refusal messages, but they can still
  influence the agent that reads them.
- **Upstream input schemas** are read to type the arguments, and enforced. A
  schema that is wrong or hostile can only restrict the calls that reach its
  own server; it cannot change what the policy decides for other tools.
- **Arguments** come from the agent, so possibly from a prompt injection.
  Policies must treat them as hostile: check their type when the schema does
  not, resolve paths (`..`, `~`, symbolic links), parse URLs strictly and
  refuse those two parsers could read differently, prefer allow-lists.
  Pattern-based deny rules can be bypassed.
- **Decisions are taken when the call arrives.** A rule that reads the file
  system sees it at that moment; a change between the decision and the
  upstream's action (a symbolic link replaced) is not seen. Keep the
  upstream server's own restrictions as a second barrier.
- **The approval prompt** shows the arguments as sent by the agent; the
  human must read them as untrusted text.
- **The `input_required` request state** (MCP 2026-07-28) is treated as
  attacker-controlled: it is a random token, and the pending decision stays
  in the guard, bound to the tool and its exact arguments, single use, with
  an expiry.

## Trusted inputs

- **The policy file** is Python code run with the guard's rights. Load
  policies from trusted sources only.
- **The configuration file** chooses the upstream commands and their
  environment. Protect it like a script.

## Data handled

- **The audit log** holds tool names, reasons, traces and, unless
  `redact_arguments = true` (the default), argument values. With redaction,
  argument values and the messages of exceptions raised by rules are
  replaced; the text rules write themselves (reasons, effect payloads) is
  kept as it is. The file is created with mode `0600` and each line is on
  disk before the call goes on (`fsync = "always"`, the default). Each line
  is chained to the previous one by its SHA-256 digest:
  `sinmonto-mcp verify-audit` detects a line changed, removed, inserted or
  moved, but not a log rewritten whole by someone who can write the file;
  keep the digest of the last line elsewhere to detect that. The log is
  bounded by count (default 10,000 records per file, one archive) and by age
  (default 30 days): older records are deleted, so copy them elsewhere if
  you must keep them.
- **The state store** (memory, or a SQLite file with `sinmonto-sqlite`) holds
  what the policy's rules put in the session context.

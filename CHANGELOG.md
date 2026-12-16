# Changelog

*[Version française](./CHANGELOG.fr.md)*

All notable changes to the packages of this repository are documented in
this file. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the packages adhere to [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
(`0.x.y` versions are unstable by convention). The three packages share
their version number, and each version depends on the matching minor
version of [sinmonto](https://github.com/RuleLabs/sinmonto). Each package
README has an "Upgrading from 0.1" section.

## [0.2.0] - unreleased

All three packages move to sinmonto 0.2 (`sinmonto>=0.2,<0.3`): conditions
can be unknown, values are exact and typed (format 1), facts can follow a
schema, and the contexts written by one evaluation are saved together.

### sinmonto-sqlite
- **Changed:** values are written with the core's public codec (format 1);
  the package's private codec is removed. Files written by 0.1 open as they
  are, with no migration step.
- **Added:** `save_all()` writes every context of one evaluation in one
  transaction: all of them or none, between threads and between processes.
- **Added:** `python -m sinmonto_sqlite verify PATH` lists the rows of a
  database file that 0.2 cannot read back (exit code 0, 1 or 2).
- **Fixed:** when several processes opened the same new file together, the
  switch to WAL could fail at once with "database is locked"; it now waits
  up to `busy_timeout`.

### sinmonto-mcp
- **Changed:** a call to tool `T` is a fact of type `mcp.tool_call/T`,
  checked against a schema built from the tool's input schema; arguments
  that do not follow it are refused. The guard enforces and advertises the
  tools and schemas read at startup.
- **Changed:** a condition the policy cannot decide refuses the call, except
  for a rule that can only allow.
- **Changed:** rules are checked at startup: a rule scoped to a tool no
  server exposes, a rule that can never run, or a rule that reads a field
  some of its facts do not have is refused. New helper `exposed_tools()`.
- **Changed:** every refusal goes through the verdict event; the decisions
  of a session are linearizable.
- **Changed:** after a human approval, the call is evaluated again if the
  session changed meanwhile, and a human refusal always wins; approvals
  still pending at shutdown are concluded as abandoned.
- **Changed:** the audit log is always hash-chained and synced to disk by
  default; a call whose record cannot be written is refused; arguments over
  the core's value limits are left out of the record. New `verify-audit`
  command and retention by count and age.
- **Changed:** policy exception messages are not sent to the client; the
  `destructive_commands` example asks for approval by default.
- **Changed:** a policy file that defines `FACT_SCHEMAS` or `ENGINE_CONFIG`
  (declarations for sinmonto-cli) is refused at startup.

### sinmonto-cli
- **Changed:** records move to version 2 (`decision.v2`, `error.v2`,
  `check.v2`): exact values in format 1, `contexts` (every context the
  evaluation wrote), rule `outcome`, condition `truth` and `detail`, the
  hops of a cascade, `has_unknowns` and `unknown_rules`. `trace_id` is
  deterministic; `--omit-trace-id` is removed.
- **Added:** exit code 7 when a rule could not decide (unknown); error codes
  `schema_violation`, `rule_error` and `runtime_error`.
- **Added:** `--payloads format1` (every value of the sinmonto universe, exactly)
  and `--max-event-bytes` (1 MiB by default).
- **Added:** a policy file may declare `FACT_SCHEMAS` and `ENGINE_CONFIG`;
  `sinmonto check` shows schemas, scopes, declarations, the truths each
  condition can take and the engine fingerprint.
- **Changed:** input is strict UTF-8 JSON: duplicate keys and numbers too
  large for a float are refused; text output escapes non-printable
  characters.
- **Changed:** the clock never goes behind a saved context the engine loads,
  for every entity of a cascade.

## [0.1.0] - 2026-12-08

First release of sinmonto-sqlite, sinmonto-mcp and sinmonto-cli, on
sinmonto 0.1.

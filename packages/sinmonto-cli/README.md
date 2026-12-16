# sinmonto-cli

*[Version française](./README.fr.md)*

The `sinmonto` command: evaluate [sinmonto](https://github.com/RuleLabs/sinmonto)
rules without writing a Python application. Use it from a terminal, a shell
script, a CI job, or a program in any language that runs the command and
reads JSON. Rules stay in Python, in a policy file; events and decisions are
JSON.

Status: 0.2.0, alpha. Python 3.11+. Depends on `sinmonto>=0.2,<0.3` and the
standard library only.

> **State:** by default, entity contexts live in memory and are **lost when
> the command ends** (the lines of one `--batch` run share them). To keep
> them between runs, use `--state FILE` (needs `sinmonto-cli[sqlite]`).

## Install

```bash
pip install sinmonto-cli            # the sinmonto command
pip install "sinmonto-cli[sqlite]"  # plus --state (sinmonto-sqlite)
```

## Quick start

A policy is a Python file that defines `register(engine, settings)` and adds
sinmonto rules to the engine. This one ([`examples/policies/iot_overheat.py`](examples/policies/iot_overheat.py))
raises an alert when a sensor reads more than 80 °C. An event describes a
fact for an entity ([`examples/events/reading.json`](examples/events/reading.json)):

```json
{
  "entity_id": "sensor-12",
  "fact": {"type": "reading", "payload": {"celsius": 91, "zone": "boiler"}}
}
```

Check the policy, then evaluate the event:

```bash
sinmonto check examples/policies/iot_overheat.py
sinmonto eval examples/policies/iot_overheat.py examples/events/reading.json --now 1767225600 --format text
```

```text
decision for sensor-12 (signal 91bc75b7-398d-5506-9578-6c21e638eea1), context v1, errors: no, unknowns: no
effects:
  ALERT from overheat: {'celsius': 91, 'alerts': 1}
contexts written:
  sensor-12 v1: {'alerts': 1}
rules, in evaluation order:
  [match]    overheat (priority 10, hop 0)
               celsius gt 80 -> true (actual: 91)
  [no match] normal_reading (priority 0, hop 0)
               celsius le 80 -> false (actual: 91)
```

Without `--format text`, the decision is JSON:

```json
{
  "schema": "sinmonto-cli.decision.v2",
  "signal_id": "91bc75b7-398d-5506-9578-6c21e638eea1",
  "entity_id": "sensor-12",
  "effects": [
    {
      "effect_type": "ALERT",
      "rule_id": "overheat",
      "payload": {"t":"dict","v":[["celsius",91],["alerts",1]]}
    }
  ],
  "has_errors": false,
  "has_unknowns": false,
  "unknown_rules": [],
  "context_version": 1,
  "contexts": {
    "sensor-12": {
      "version": 1,
      "timestamp": "1767225600",
      "causality": [
        "436c861d-7a3b-5993-842e-29c13601507a"
      ],
      "values": {"t":"dict","v":[["alerts",1]]}
    }
  },
  "trace": {
    "trace_id": "9c825997-51a0-5c58-918b-838a5d7865fc",
    "evaluation_order": [
      "overheat",
      "normal_reading"
    ],
    "hops": [
      {
        "signal_id": "91bc75b7-398d-5506-9578-6c21e638eea1",
        "entity_id": "sensor-12",
        "depth": 0,
        "parent_signal_id": null,
        "status": "evaluated",
        "context_version": 1
      }
    ],
    "rules": [
      {
        "rule_id": "overheat",
        "priority": 10,
        "outcome": "matched",
        "hop": 0,
        "entity_id": "sensor-12",
        "trigger_signal_id": "91bc75b7-398d-5506-9578-6c21e638eea1",
        "error": null,
        "condition": {
          "kind": "field",
          "description": "celsius gt 80",
          "truth": "true",
          "actual_value": 91,
          "detail": null,
          "children": []
        }
      },
      {
        "rule_id": "normal_reading",
        "priority": 0,
        "outcome": "not_matched",
        "hop": 0,
        "entity_id": "sensor-12",
        "trigger_signal_id": "91bc75b7-398d-5506-9578-6c21e638eea1",
        "error": null,
        "condition": {
          "kind": "field",
          "description": "celsius le 80",
          "truth": "false",
          "actual_value": 91,
          "detail": null,
          "children": []
        }
      }
    ]
  }
}
```

More examples, each with its events in [`examples/`](examples/): failed
logins and account locking (`login_attempts.py`), payment review
(`payment_review.py`, run with `--decimal`), tool calls of an AI agent
(`agent_tools.py`).

## Policies

A policy file defines `register(engine, settings)`: the command builds the
engine, calls `register`, then `compile()`. `--settings FILE` gives the JSON
object passed as `settings` (default `{}`). What a policy or a rule prints
goes to stderr, never into the output.

Because the command builds the engine, a policy file may also declare, at
module level, what only the engine's constructor accepts:

- `FACT_SCHEMAS`: a list of `sinmonto.FactSchema`. A fact of a declared type
  is checked before any rule runs: one that does not follow its schema is
  invalid input (exit code 3, error code `schema_violation`). `compile()`
  refuses a rule scoped with `on=` whose condition can never be true, or
  never false, on a valid fact.
- `ENGINE_CONFIG`: a `sinmonto.EngineConfig` (`rule_error_policy`,
  `max_derived_depth`).

The example policies declare their schemas, scope each rule to its fact
type with `on=`, and declare what each rule produces (`emits`, `writes`,
`derives`); `sinmonto check` then shows that none of their rules can be
unknown.

`sinmonto check` describes a policy: schemas, engine configuration, and for
each rule its priority, scope, condition, the truth values the condition can
take (`true`, `false`, `unknown`), its declaration, and the engine
fingerprint. `--format json` gives the same as a record
(`"schema": "sinmonto-cli.check.v2"`).

The file convention is the one of [sinmonto-mcp](../sinmonto-mcp/), but a
guard policy is decided by the guard, which builds typed tool-call facts
from the servers' schemas and produces verdict events: check it with
`sinmonto-mcp --check`, against the real servers. The guard refuses a policy
file that defines `FACT_SCHEMAS` or `ENGINE_CONFIG`.

## Events (input)

One JSON object per event: a file, standard input, or one line per event
with `--batch`.

| Field | Required | Meaning |
|---|---|---|
| `entity_id` | yes | non-empty string: the entity whose context the rules see |
| `fact` | no | without a fact, the signal is a timer |
| `fact.type` | with `fact` | non-empty string (`Fact.fact_type`) |
| `fact.payload` | with `fact` | the values the conditions read (see below) |
| `fact.id` | no | UUID string (default: generated) |
| `fact.timestamp` | no | number or numeric string, read exactly as `Decimal` (default: the command's clock) |
| `fact.causality` | no | list of UUID strings |
| `signal.type` | no | default: the fact type, or `"timer"` |
| `signal.id`, `signal.timestamp` | no | as for the fact |

- **Strict JSON**, read as UTF-8 (a byte order mark at the start is
  accepted): `NaN` and `Infinity` are refused, and so is an object with a
  duplicate key, which JSON parsers read differently.
- **Payloads.** With `--payloads json` (default), the payload is a JSON
  object. A non-integer number is read as the nearest `float`, or exactly as
  a `Decimal` with `--decimal` (use it for amounts); a number too large for
  a float (`1e400`) is refused rather than turned into an infinity. With
  `--payloads format1`, the payload is the
  [format-1 encoding](https://github.com/RuleLabs/sinmonto/blob/main/docs/codec-format.md)
  of a mapping, `{"t":"dict","v":[[key, value], ...]}`, which holds every
  value of the sinmonto universe exactly: decimals, dates and instants,
  UUIDs, bytes, tuples, sets, non-text keys. The JSON whitespace and number
  spelling are free; the structure must follow the format (tags, sorted
  sets).
- **Size.** An event larger than `--max-event-bytes` (1 MiB by default) is
  invalid input; in a batch the line gets an error line and the batch goes
  on. Payloads nested more than 100 levels deep are refused.
- Unknown fields and wrong types are invalid input (exit code 3), with a
  message that names the field.
- An event is only data: it is never evaluated or imported.

## Decisions (output)

One JSON object per decision (`"schema": "sinmonto-cli.decision.v2"`):

- `signal_id`, `entity_id`, `effects` (`effect_type`, `rule_id`,
  `payload`), `has_errors`, `has_unknowns`, `unknown_rules` (the rules
  whose condition was unknown, in evaluation order), `context_version`;
- `contexts`: every context the evaluation wrote, by entity, with its
  `version`, `timestamp`, `causality` and `values`. These are the contexts
  this evaluation saved, even if another process writes the same entities
  right after;
- `trace`: `trace_id`, `evaluation_order`, `hops` (each signal of the
  cascade: `signal_id`, `entity_id`, `depth`, `parent_signal_id`, `status`,
  `context_version`) and, for each candidate rule, `rule_id`, `priority`,
  `outcome` (`matched`, `not_matched`, `unknown` or `error`), `hop`,
  `entity_id`, `trigger_signal_id`, `error` and the `condition` tree
  (`kind`, `description`, `truth`, `actual_value`, `detail`, `children`).
  `detail` says why a field is unknown (`"field 'amount' is missing"`).

**Values are exact.** Effect payloads, context values and the values read
by conditions are written in sinmonto's canonical format 1: one encoding
per value, every type kept (`{"t":"decimal","v":"1000.10"}` is a decimal,
`"1000.10"` a string). Integers, text, booleans, `null`, finite floats and
lists are plain JSON. Each value is written on one line, in its canonical
text, even in an indented decision. To read one back in Python:

```python
import json
from sinmonto import codec

decision = json.loads(output)
payload = codec.decode(json.dumps(decision["effects"][0]["payload"], separators=(",", ":")))
```

Identifiers are strings; timestamps are exact decimal strings. A single
decision is indented; in `--batch`, each decision is one line.

With `--format text`, the decision is a tree for people: values are written
like Python literals, rules are marked `[match]`, `[no match]`,
`[unknown]` (with the reason) or `[error]` (with the message), and a cascade
lists its signals. Characters of names and messages that are not printable
are escaped, so that an event cannot forge lines.

## Batch mode

```bash
sinmonto eval examples/policies/login_attempts.py examples/events/logins.jsonl --batch
```

One event per input line, one decision per output line (JSON Lines),
written and flushed as each line is evaluated. Blank lines are skipped.
Contexts are shared by the lines of the run. An invalid line gives an error
line in its place (`"schema": "sinmonto-cli.error.v2"`), and the batch goes
on:

```json
{"schema":"sinmonto-cli.error.v2","line":2,"error":{"code":"invalid_input","message":"event: expected a JSON object"}}
```

Error codes: `invalid_input`, `schema_violation`, `rule_error` (a rule
failed under `rule_error_policy="fail_loud"`) and `runtime_error`.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | `--fail-on`: a decision produced an effect of a listed type |
| 2 | usage error (invalid option, `--state` without `sinmonto-cli[sqlite]`) |
| 3 | invalid input (unreadable file, invalid JSON, invalid event, event too large, a fact that does not follow its schema) |
| 4 | invalid policy or settings (missing file, import error, invalid `FACT_SCHEMAS` or `ENGINE_CONFIG`, `register()` or `compile()` failure, unreadable `--settings`) |
| 5 | rule errors: a decision has `has_errors` (a rule raised, a derived signal was dropped), or a rule failed under `fail_loud` |
| 6 | runtime error: `ClockError`, `StaleContextError`, `BackendError` (state file), output closed |
| 7 | unknowns: a decision has `has_unknowns`, a candidate rule could not decide |

In a batch, the most severe outcome wins: 6 > 3 > 5 > 7 > 1 > 0. Codes 2 and 4
stop the command before any evaluation.

A condition is unknown when it cannot be answered on the fact: a missing
field, values that cannot be compared (a text with a number), a NaN. Such a
rule does not fire, and code 7 says so instead of letting the decision pass
as complete. Scope rules with `on=` and declare `FACT_SCHEMAS`: `sinmonto
check` then shows which rules can still be unknown.

## Reproducible output

The command's clock is injected into the engine; the engine never reads
time. With `--now T`, every event is evaluated at instant `T`, and
identifiers missing from the events are derived from the input (UUID
version 5 of the event's line number, the payload reading and the event's
text). The same input and policy then give byte-identical output, `trace_id`
included (sinmonto 0.2 derives it from the engine and the evaluation):

```bash
sinmonto eval policy.py events.jsonl --batch --now 1767225600 > expected.jsonl
```

Without `--now`, the clock is the system clock in nanoseconds, never going
backwards.

## State between runs

```bash
sinmonto eval examples/policies/iot_overheat.py examples/events/reading.json --state state.db
```

With `--state FILE`, entity contexts are kept in that SQLite file
(sinmonto-sqlite) between runs; `--namespace NAME` separates tenants in one
file. Facts are not kept. Without `--now`, the clock never goes behind the
saved context of an entity the engine loads, for the root entity as for the
entities of a cascade: a context saved by a clock that was ahead does not
cause an error. A `--now` earlier than a saved context makes the engine
raise `ClockError` (exit code 6), as its contract requires.

## From a shell script or a CI job

[`examples/shell/ci_gate.sh`](examples/shell/ci_gate.sh) fails when one of
the tool calls an agent plans is denied:

```bash
#!/usr/bin/env bash
# Fail a CI job when one of the tool calls an AI agent plans is denied.
# Usage: ci_gate.sh [POLICY] [EVENTS]   (run from packages/sinmonto-cli)
set -u
policy="${1:-examples/policies/agent_tools.py}"
events="${2:-examples/events/agent_calls.jsonl}"

sinmonto eval "$policy" "$events" --batch --format text --fail-on DENY
status=$?

case "$status" in
  0) echo "gate: passed" ;;
  1) echo "gate: at least one call is denied" ;;
  7) echo "gate: a rule could not decide on a call (unknown)" ;;
  *) echo "gate: error, exit code $status" ;;
esac
exit "$status"
```

## From another language

Any language that can start a process and read lines can use the command.
[`examples/node/stream.mjs`](examples/node/stream.mjs) sends sensor
readings to `sinmonto eval --batch` and reads one decision per line:

```js
// Send sensor readings to `sinmonto eval --batch` and read one decision per
// line. Run from packages/sinmonto-cli: node examples/node/stream.mjs
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";

const child = spawn("sinmonto", ["eval", "examples/policies/iot_overheat.py", "--batch"], {
  stdio: ["pipe", "pipe", "inherit"],
});

for (const celsius of [72, 85, 91, 95]) {
  const event = { entity_id: "sensor-12", fact: { type: "reading", payload: { celsius } } };
  child.stdin.write(JSON.stringify(event) + "\n");
}
child.stdin.end();

for await (const line of createInterface({ input: child.stdout })) {
  const decision = JSON.parse(line);
  const effects = decision.effects.map((e) => e.effect_type).join(", ") || "no effect";
  console.log(`${decision.entity_id} v${decision.context_version}: ${effects}`);
}

const code = await new Promise((resolve) => child.on("close", resolve));
process.exit(code);
```

It prints:

```text
sensor-12 v1: no effect
sensor-12 v2: ALERT
sensor-12 v3: ALERT
sensor-12 v4: ALERT, MAINTENANCE
```

## Options

```text
sinmonto check POLICY [--settings FILE] [--format text|json]
sinmonto eval  POLICY [INPUT] [--batch] [--settings FILE] [--format json|text]
               [--now DECIMAL] [--state FILE] [--namespace NAME]
               [--fail-on EFFECT_TYPE ...] [--payloads json|format1] [--decimal]
               [--max-event-bytes N]
sinmonto --version
```

`INPUT` is a file, or `-` (default) for standard input. `sinmonto --help`
and `sinmonto eval --help` describe every option and the exit codes.
`--settings` is strict JSON too; its non-integer numbers are floats.

## Threat model

- **The policy is code**: the command imports and runs it with your rights,
  like a script. Never load a policy you do not trust.
- **Events are data**: parsed as strict JSON, checked, size-bounded, never
  evaluated. A rule that receives events from an untrusted source must
  treat their values as hostile.
- The output and the `--state` file contain values from the events and the
  contexts: protect them like application data.

See [`SECURITY.md`](SECURITY.md).

## What 0.2 does not do

- Rules are written in Python: there are no declarative rules (YAML, JSON).
- No HTTP service: the command evaluates and exits.
- `--state` keeps contexts, not facts.

## Upgrading from 0.1

- Records are version 2 (`decision.v2`, `error.v2`, `check.v2`). In a
  decision, `context` and `evaluated_at` are replaced by `contexts` (every
  entity written), the rules have `outcome` instead of `matched`, the
  conditions `truth` instead of `result`, plus `has_unknowns`,
  `unknown_rules`, `hops` and `detail`.
- Values are exact (format 1) instead of a lossy conversion: a decimal is
  `{"t":"decimal","v":"1.20"}`, no longer `"1.20"`; a mapping inside a value
  is `{"t":"dict","v":[...]}`.
- `--omit-trace-id` is gone: `trace_id` is deterministic.
- New exit code 7 for unknown conditions. With sinmonto 0.2 a missing field
  is unknown, not false: scope rules with `on=` or test `exists()`.
- Input is stricter: duplicate keys and numbers too large for a float are
  refused, events are limited to `--max-event-bytes`, and a fact that does
  not follow a declared schema is refused.
- A policy can declare `FACT_SCHEMAS` and `ENGINE_CONFIG`.

## Tests

The tests run the real command in a subprocess: `check` in text and JSON,
`eval` from a file and from stdin, JSON and text output, exact values read
back with the codec, format-1 payloads, cascades over several entities,
batch mode with error lines, event size limits, UTF-8 input, every exit
code and their precedence, `--fail-on`, byte-identical output with `--now`,
state kept between runs with SQLite (and lost without it), a saved context
dated in the future, the four domain examples, the shell script above, and
the Node.js program above (in CI). A test checks that the command imports
only public sinmonto names, and that its policy loader behaves like
sinmonto-mcp's.

## Project

- License: Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs and questions: GitHub issues. Code contributions are not accepted.
- Security: see [`SECURITY.md`](SECURITY.md).
- "sinmonto" is the name of the project; the license does not grant the use
  of the name.

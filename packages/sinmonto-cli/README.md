# sinmonto-cli

*[Version française](./README.fr.md)*

The `sinmonto` command: evaluate [sinmonto](https://github.com/RuleLabs/sinmonto)
rules without writing a Python application. Use it from a terminal, a shell
script, a CI job, or a program in any language that runs the command and
reads JSON. Rules stay in Python, in a policy file; events and decisions are
JSON.

Status: 0.1.0, alpha. Python 3.11+. Depends on `sinmonto>=0.1.0,<0.2` and the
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
decision for sensor-12 (signal 761b14f9-395a-5ba6-867c-b4578d4daf11), context v1, errors: no
effects:
  ALERT from overheat: {"celsius": 91, "alerts": 1}
rules, in evaluation order:
  [match]    overheat (priority 10, hop 0)
               celsius gt 80 -> True (actual: 91)
  [no match] normal_reading (priority 0, hop 0)
               celsius lte 80 -> False (actual: 91)
```

Without `--format text`, the decision is JSON (here with `--omit-trace-id`):

```json
{
  "schema": "sinmonto-cli.decision.v1",
  "signal_id": "761b14f9-395a-5ba6-867c-b4578d4daf11",
  "entity_id": "sensor-12",
  "effects": [
    {
      "effect_type": "ALERT",
      "rule_id": "overheat",
      "payload": {
        "celsius": 91,
        "alerts": 1
      }
    }
  ],
  "has_errors": false,
  "context_version": 1,
  "context": {
    "alerts": 1
  },
  "evaluated_at": "1767225600",
  "trace": {
    "evaluation_order": [
      "overheat",
      "normal_reading"
    ],
    "rules": [
      {
        "rule_id": "overheat",
        "priority": 10,
        "matched": true,
        "hop": 0,
        "trigger_signal_id": "761b14f9-395a-5ba6-867c-b4578d4daf11",
        "condition": {
          "kind": "field",
          "description": "celsius gt 80",
          "result": true,
          "actual_value": 91,
          "children": []
        }
      },
      {
        "rule_id": "normal_reading",
        "priority": 0,
        "matched": false,
        "hop": 0,
        "trigger_signal_id": "761b14f9-395a-5ba6-867c-b4578d4daf11",
        "condition": {
          "kind": "field",
          "description": "celsius lte 80",
          "result": false,
          "actual_value": 91,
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

## Events (input)

One JSON object per event: a file, standard input, or one line per event
with `--batch`.

| Field | Required | Meaning |
|---|---|---|
| `entity_id` | yes | non-empty string: the entity whose context the rules see |
| `fact` | no | without a fact, the signal is a timer |
| `fact.type` | with `fact` | non-empty string (`Fact.fact_type`) |
| `fact.payload` | with `fact` | JSON object: what `Field(...)` conditions read |
| `fact.id` | no | UUID string (default: generated) |
| `fact.timestamp` | no | number or numeric string, read as `Decimal` (default: the command's clock) |
| `fact.causality` | no | list of UUID strings |
| `signal.type` | no | default: the fact type, or `"timer"` |
| `signal.id`, `signal.timestamp` | no | as for the fact |

- Strict JSON: `NaN` and `Infinity` are refused. Non-integer numbers are
  `float` by default, `Decimal` with `--decimal` (use it for exact amounts).
- Unknown fields, wrong types and payloads nested more than 100 levels are
  invalid input (exit code 3), with a message that names the field.
- Payload values are plain JSON: there is no decoding of UUIDs, bytes or
  sets in the input.
- An event is only data: it is never evaluated or imported.

## Decisions (output)

One JSON object per decision (`"schema": "sinmonto-cli.decision.v1"`):
`signal_id`, `entity_id`, `effects` (`effect_type`, `rule_id`,
`payload`), `has_errors`, `context_version`, `context` (the root entity's
context after the decision), `evaluated_at`, and `trace` with `trace_id`,
`evaluation_order` and, for each evaluated rule, `rule_id`, `priority`,
`matched`, `hop`, `trigger_signal_id` and the full `condition` tree (`kind`,
`description`, `result`, `actual_value`, `children`). In a cascade over
several entities, `context` is the root entity's only.

Values JSON cannot hold are converted, so the output is not a lossless round
trip: `Decimal` → exact string (`"1.20"`), `UUID` → string, `bytes` →
base64 string, tuple → array, set → array sorted by the elements' JSON
text, non-finite float → `"NaN"`, `"Infinity"` or `"-Infinity"`, other
objects → their `repr`, non-string keys → strings.

A single decision is indented; in `--batch`, each decision is one line.

## Batch mode

```bash
sinmonto eval examples/policies/login_attempts.py examples/events/logins.jsonl --batch
```

One event per input line, one decision per output line (JSON Lines),
written and flushed as each line is evaluated. Blank lines are skipped.
Contexts are shared by the lines of the run. An invalid line gives an error
line in its place, and the batch goes on:

```json
{"schema":"sinmonto-cli.error.v1","line":2,"error":{"code":"invalid_input","message":"event: expected a JSON object"}}
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | `--fail-on`: a decision produced an effect of a listed type |
| 2 | usage error (invalid option, `--state` without `sinmonto-cli[sqlite]`) |
| 3 | invalid input (unreadable file, invalid JSON, invalid event) |
| 4 | invalid policy or settings (missing file, import error, `register()` or `compile()` failure, unreadable `--settings`) |
| 5 | rule errors: a decision has `has_errors` (a rule raised, for example) |
| 6 | runtime error: `ClockError`, `StaleContextError`, `BackendError` (state file) |

In a batch, the most severe outcome wins: 6 > 3 > 5 > 1 > 0. Codes 2 and 4
stop the command before any evaluation.

## Reproducible output

The command's clock is injected into the engine; the engine never reads
time. With `--now T`, every event is evaluated at instant `T`, and
identifiers missing from the events are derived from the input (UUID
version 5 of the event's line number and canonical JSON). The same input
and policy then give the same output, **except `trace_id`**, a random UUID
by sinmonto's contract; `--omit-trace-id` leaves it out:

```bash
sinmonto eval policy.py events.jsonl --batch --now 1767225600 --omit-trace-id > expected.jsonl
```

Without `--now`, the clock is the system clock, never going backwards.

## State between runs

```bash
sinmonto eval examples/policies/iot_overheat.py examples/events/reading.json --state state.db
```

With `--state FILE`, entity contexts are kept in that SQLite file
(sinmonto-sqlite) between runs; `--namespace NAME` separates tenants in one
file. Facts are not kept. Before each event, the clock is kept from going
behind the entity's last saved context. A `--now` earlier than that context
makes the engine raise `ClockError` (exit code 6), as its contract requires.

## Policies

The same convention as [sinmonto-mcp](../sinmonto-mcp/): a Python file that
defines `register(engine, settings)`; `--settings FILE` gives the JSON
object passed as `settings` (default `{}`). The command calls `register`,
then `compile()`. What a policy or a rule prints goes to stderr, never into
the output.

So a sinmonto-mcp guard policy can be tested with `sinmonto eval` (with
sinmonto-mcp installed for its helpers): give it events shaped like the
guard's tool calls, `{"entity_id": "...", "fact": {"type":
"mcp.tool_call", "payload": {"tool": "write_file", "arguments": {...},
"arg.path": "...", ...}}}`. The guard's verdict events are not simulated.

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
               [--fail-on EFFECT_TYPE ...] [--decimal] [--omit-trace-id]
sinmonto --version
```

`INPUT` is a file, or `-` (default) for standard input. `sinmonto --help`
and `sinmonto eval --help` describe every option and the exit codes.

## Threat model

- **The policy is code**: the command imports and runs it with your rights,
  like a script. Never load a policy you do not trust.
- **Events are data**: parsed as strict JSON, checked, never evaluated. A
  rule that receives events from an untrusted source must treat their values
  as hostile.
- The output and the `--state` file contain values from the events and the
  contexts: protect them like application data.

See [`SECURITY.md`](SECURITY.md).

## Limits of 0.1

- Rules are written in Python; declarative rules (YAML, JSON) are not part
  of this release.
- No HTTP service: the command evaluates and exits.
- Only the root entity's context is in the output.
- `--state` keeps contexts, not facts.

## Tests

The tests run the real command in a subprocess: `check`, `eval` from a file
and from stdin, JSON and text output, batch mode with error lines, every
exit code and their precedence, `--fail-on`, byte-identical output with
`--now` and `--omit-trace-id`, state kept between runs with SQLite (and lost
without it), the four domain examples, the shell script above, the Node.js
program above (in CI), and a sinmonto-mcp policy evaluated by the command.
A test checks that the command imports only public sinmonto names.

## Project

- License: Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs and questions: GitHub issues. Code contributions are not accepted.
- Security: see [`SECURITY.md`](SECURITY.md).
- "sinmonto" is the name of the project; the license does not grant the use
  of the name.

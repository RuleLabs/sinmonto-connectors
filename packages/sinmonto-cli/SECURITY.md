# sinmonto-cli: threat model and security policy

To report a vulnerability, use GitHub's private vulnerability reporting on
the repository (**Security** tab, **Report a vulnerability**); see the
repository's [`SECURITY.md`](../../SECURITY.md). Do not report it in a public
issue.

## Trusted input: the policy

The policy file is Python code. `sinmonto check` and `sinmonto eval` import
it and run it with the rights of the user who runs the command, like a
script. **Never load a policy you do not trust.** The `--settings` file is
passed to the policy as data.

## Untrusted input: the events

An event is only data. It is never evaluated, imported or executed.

- **Size.** An event larger than `--max-event-bytes` (1 MiB by default) is
  refused before it is parsed; in a batch the line gets an error line and
  the batch goes on. Payloads nested deeper than 100 levels are refused.
- **Strict JSON.** Input is read as UTF-8. `NaN`, `Infinity` and objects
  with a duplicate key are refused, so two JSON parsers cannot read the same
  event differently. A number too large for a float (`1e400`) is refused
  instead of becoming an infinity.
- **Checked.** Each field is checked by name and type; a fact of a type the
  policy declares in `FACT_SCHEMAS` is checked against its schema before any
  rule sees it. A failed check is an invalid input (exit code 3), never a
  silent default.
- **Exact values.** With `--decimal` or `--payloads format1`, values reach
  the rules and the output without rounding; the output writes each value
  in sinmonto's canonical format 1, one encoding per value, so a decimal
  cannot pass for a string or the reverse.

A rule decides what to do with the values, so a policy that receives events
from an untrusted source must treat them as hostile (as any code reading
untrusted JSON).

## Output

- JSON output is written by the codec and the standard JSON encoder: an
  event cannot break the record structure.
- With `--format text`, non-printable characters in identifiers, values and
  messages (newlines, terminal escape sequences) are escaped, so an event
  cannot forge lines or control the terminal.
- Text the policy or a rule prints goes to stderr, never into the output.

## Data handled

- The output (JSON or text) contains the decisions, their full traces and
  the values read from the events. Treat it like the events themselves.
- With `--state FILE`, entity contexts are stored in that SQLite file (by
  sinmonto-sqlite). Protect it like application data.
- Without `--state`, nothing is written to disk.

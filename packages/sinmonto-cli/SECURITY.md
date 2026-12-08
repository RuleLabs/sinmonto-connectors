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

An event is only data. It is parsed with `json.loads` (strict JSON: no
`NaN` or `Infinity`), checked field by field, and passed to the rules as a
fact payload. It is never evaluated, imported or executed. A rule decides
what to do with it, so a policy that receives events from an untrusted
source must treat their values as hostile (as any code reading untrusted
JSON).

## Data handled

- The output (JSON or text) contains the decisions, their full traces and
  the values read from the events. Treat it like the events themselves.
- With `--state FILE`, entity contexts are stored in that SQLite file (by
  sinmonto-sqlite). Protect it like application data.
- Without `--state`, nothing is written to disk.

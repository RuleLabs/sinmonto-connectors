# Security policy

*[Version française](./SECURITY.fr.md)*

## Supported versions

| Package | Version | Supported |
|---|---|---|
| `sinmonto-sqlite` | 0.1.x | Yes |
| `sinmonto-mcp` | 0.1.x | Yes |
| `sinmonto-cli` | 0.1.x | Yes |

## Report a vulnerability

Report a vulnerability privately through GitHub's private vulnerability
reporting: on the repository's **Security** tab, choose **Report a
vulnerability**.

Do not report a vulnerability in a public issue, pull request or discussion.

A useful report gives the package and version, the problem and its impact,
the smallest setup that reproduces it, and the Python version and platform.

## What to expect

The project has a single maintainer. Reports are handled on a best-effort
basis, without a guaranteed response time. A confirmed vulnerability is fixed
in a `0.1.n` release and described in a GitHub security advisory.

## Scope

- `sinmonto-sqlite`: the stores and their encoding. Protecting the database
  file (permissions, encryption at rest, backups) is up to the application.
- `sinmonto-mcp`: the guard, within its threat model (see
  [`packages/sinmonto-mcp/SECURITY.md`](packages/sinmonto-mcp/SECURITY.md)).
  It is a policy layer, not a sandbox. A policy that allows a dangerous call
  is a policy problem, not a vulnerability of the guard; a call that bypasses
  a policy that should have refused it is in scope.

- `sinmonto-cli`: the command, within its threat model (see
  [`packages/sinmonto-cli/SECURITY.md`](packages/sinmonto-cli/SECURITY.md)):
  the policy is code run like a script, events are data never evaluated.

Policies and rule actions are application code, run in the same process
without a sandbox: evaluating rules from an untrusted source is outside this
policy. Vulnerabilities of the sinmonto core are reported on the sinmonto
repository.

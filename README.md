# sinmonto-connectors

*[Version française](./README.fr.md)*

Open source connectors and tools for the [sinmonto](https://github.com/RuleLabs/sinmonto)
decision engine. Three independent Python distributions live in this
repository:

| Package | What it does | Dependencies |
|---|---|---|
| [`sinmonto-sqlite`](packages/sinmonto-sqlite/) | Durable `ContextStore` and `FactStore` on SQLite: atomic version check between threads and processes, typed storage without `pickle`, retention, namespaces | `sinmonto` only (standard library `sqlite3`) |
| [`sinmonto-cli`](packages/sinmonto-cli/) | The `sinmonto` command: evaluate rules from a terminal, a script, a CI job or another language, with JSON events in and JSON decisions out | `sinmonto` only; `sinmonto-sqlite` optional |
| [`sinmonto-mcp`](packages/sinmonto-mcp/) | A guard for the tool calls of AI agents over MCP: sinmonto rules decide `ALLOW`, `DENY` or `REQUIRE_APPROVAL`, the guard executes, every decision is audited with its trace | `sinmonto`, `mcp` (official SDK); `sinmonto-sqlite` optional |

sinmonto is a general decision engine: AI agents, security, operations and
IoT, e-commerce, finance and more. The connectors depend on sinmonto, never
the other way around; the sinmonto core stays free of dependencies.

All packages are free software under the Apache-2.0 license, and stay free.

## Install

Each package installs on its own from PyPI (Python 3.11 or later):

```bash
pip install sinmonto-sqlite   # durable stores
pip install sinmonto-cli      # the sinmonto command
pip install sinmonto-mcp      # the MCP guard
```

With [uv](https://docs.astral.sh/uv/), the MCP guard also runs without a
separate install step: `uvx sinmonto-mcp --config /absolute/path/guard.toml`.
Each package README has a quick start.

Try sinmonto in your browser, without installing anything:
[sinmonto.pages.dev](https://sinmonto.pages.dev/).

## Layout

```text
packages/sinmonto-sqlite/   the SQLite stores, their README and tests
packages/sinmonto-cli/      the sinmonto command, examples, README and tests
packages/sinmonto-mcp/      the MCP guard, example policies, README and tests
conformance/                shared conformance suite for ContextStore / FactStore
                            implementations (not distributed)
```

## Run the tests

From a clone, with Python 3.11 or later:

```bash
python -m venv .venv && . .venv/bin/activate
pip install "sinmonto>=0.2,<0.3" ./packages/sinmonto-sqlite "./packages/sinmonto-mcp[sqlite]" ./packages/sinmonto-cli
cd packages/sinmonto-sqlite/tests && python -m unittest && cd -
cd packages/sinmonto-mcp/tests && python -m unittest && cd -
cd packages/sinmonto-cli/tests && python -m unittest && cd -
```

The tests only use the standard library `unittest`.

## Project

- License: Apache-2.0. Copyright 2026 Clarel Gnimadi.
- Bugs and questions: GitHub issues. Code contributions are not accepted;
  see [`CONTRIBUTING.md`](CONTRIBUTING.md).
- Changes: see [`CHANGELOG.md`](CHANGELOG.md).
- Security: see [`SECURITY.md`](SECURITY.md).
- "sinmonto" is the name of the project; the license does not grant the use
  of the name.

# Groundwork

Groundwork is a semantic layer that agents query through MCP. It reads the metadata of your data sources, writes a bundle of Markdown concepts that people review in Git, and serves that bundle as tools an agent can call. Data stays where it lives: every number in an answer comes from a query the caller was allowed to run.

## The story

Sources are **surveyed**. Drafts are **written**, **verified** and **published** as a bundle. A server **answers** questions from it. A harness **stages** trials, judges **rule** on each, and a gate **admits** what ships. A watcher **reconciles** the bundle when sources change.

## Commands

| Command | Does |
|---|---|
| `groundwork init` | writes `groundwork.yaml` |
| `groundwork preflight` | checks read access, the absence of write access, and expected cost |
| `groundwork build` | surveys sources and writes draft concepts |
| `groundwork verify` | records a person's review of concepts |
| `groundwork watch` | reconciles the bundle with changed sources |
| `groundwork extract` | turns statement documents into checked ledger facts |
| `groundwork serve` | serves the bundle as an MCP server |
| `groundwork evaluate` | runs the evaluation harness |
| `groundwork evolve` | classifies evaluation failures |
| `groundwork deploy` | ships a release that passed the gate |

## Development

```sh
uv sync
uv run pytest
```

Standards are in [`docs/standards.md`](docs/standards.md) and [`docs/naming.md`](docs/naming.md); every rule there is checked in CI.

## License

Copyright 2026 The Groundwork Authors. All rights reserved. See [`NOTICE`](NOTICE) for third-party material.

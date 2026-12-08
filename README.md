# Groundwork

Groundwork is a semantic layer that agents query through MCP. It reads the metadata of your data sources, writes a bundle of Markdown concepts that people review in Git, and serves that bundle as tools an agent can call. Data stays where it lives: every number in an answer comes from a query the caller was allowed to run.

## The story

Sources are **surveyed**. Concepts are **drafted**, **verified** and **published** as a bundle. A server **answers** questions from it. A harness **stages** trials, judges **rule** on each, and a gate **admits** what ships. A watcher **reconciles** the bundle when sources change.

## Commands

| Command | Does |
|---|---|
| `groundwork init` | writes `groundwork.yaml` |
| `groundwork preflight` | checks read access, the absence of write access, and expected cost |
| `groundwork build` | surveys sources and writes draft concepts |
| `groundwork verify` | records a person's review of concepts |
| `groundwork serve` | serves the bundle as an MCP server |
| `groundwork watch` | reconciles the bundle with changed sources, and pushes the edits on a branch |
| `groundwork extract` | turns statement PDFs in Cloud Storage into checked ledger facts |
| `groundwork evaluate` | runs the evaluation harness |
| `groundwork evolve` | classifies evaluation failures |
| `groundwork deploy` | ships a release that passed the gate |
| `groundwork bridge` | scores whether definitions help retrieval, on a corpus of databases and questions |
| `groundwork solve` | has the agent model write SQL for the same questions through each arm, and measures execution accuracy |
| `groundwork smoke` | asks a few of them of the served product, through the real MCP server, and counts failed tool calls |

## Documentation

| Read | For |
|---|---|
| [Architecture](docs/architecture.md) | the story, the chapters, the layers, the seams, and where state lives |
| [Configuration](docs/configuration.md) | every `groundwork.yaml` key, with its default and rule |
| [Security](docs/security.md) | the access model, the OAuth facade, guardrails, and known residuals |
| [Evaluation](docs/evaluation.md) | the harness, arms, oracles, judges, statistics, and the gate |
| [Packs](docs/packs.md) | how to write a domain pack, with finance and retail as examples |
| [Operations](docs/operations.md) | the commands in order, the image, schedules, deploy and rollback |

## Development

```sh
uv sync
uv run pytest
```

Standards are in [`docs/standards.md`](docs/standards.md) and [`docs/naming.md`](docs/naming.md); every rule there is checked in CI.

## License

MIT; see [`LICENSE`](LICENSE). Copyright 2026 The Groundwork Authors. See [`NOTICE`](NOTICE) for third-party material.

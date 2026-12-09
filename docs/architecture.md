# Architecture

Groundwork is a semantic layer that agents query through MCP. It describes your data in a bundle of Markdown concepts and serves that bundle as tools. The data never moves: every number an agent reports comes from a query the caller ran with their own credentials.

This page covers the story the code tells, the chapters that tell it, the layers between them, the seams, and where state lives.

## The story

```
 sources ──survey──▶ drafts ──verify──▶ bundle (Git) ──answer──▶ agent
    ▲                  │                   │    ▲
    │               publish                │    │ reconcile
    │                                      │    │
    └──────────────── watcher ◀────────────┘────┘

 bundle ──stage──▶ trials ──rule──▶ verdicts ──▶ report ──admit──▶ deploy
```

| Step | What happens | Chapter |
|---|---|---|
| **Surveyed** | Each source reads the metadata of what it holds: tables, columns, logs, prefixes, filings. No data values are read. | `sources` |
| **Drafted** | A writer model drafts a description, tags and column notes from declared metadata. Joins are proven against the data before they are written. | `build` |
| **Verified** | A person records a review. A concept is human-reviewed only while its content is unchanged since that review. | `build` |
| **Published** | Concepts are written to the bundle folder with fresh `index.md` files, a `log.md` entry, and validation against the OKF rules. | `bundle` |
| **Answered** | The MCP server finds concepts for the caller, runs read-only queries and certified metrics as the caller, and shows only what the caller may see. | `retrieval`, `server` |
| **Staged** | The evaluation harness expands questions into trials: one per question, arm and run. | `evaluation` |
| **Judged** | A deterministic judge rules on each trial. No model decides a verdict. | `evaluation` |
| **Admitted** | The gate reads the report and admits a release only when every rule passes. | `release` |
| **Reconciled** | The watcher compares sources with the bundle by fingerprint, applies safe facts and proposes the rest for review. | `watch` |

## Chapters

Each package under `groundwork/` is a chapter.

| Chapter | What it holds |
|---|---|
| `core` | The values (the nouns of the story), the seams (the only interfaces), the error family rooted in `Error`, the shared number reader, the shared rule for which columns hold text and how long a short value is (`texts`), and the shared SQL lineage reader that resolves the columns a statement reads, by role, back to their tables. |
| `settings` | `groundwork.yaml`, parsed and validated, and the starter template `init` writes. |
| `sources` | One module per source: `bigquery`, `logs` (Cloud Logging), `storage` (Cloud Storage), `xbrl` (filed financial facts) and `sqlite` (a local database file, read-only). Fingerprints and freshness rules shared by all. |
| `credentials` | The three credential modes (`service`, `group`, `user`), the read-only scopes, and the vault that keeps users' refresh tokens. |
| `bundle` | Reading and writing OKF concept files, frontmatter, links, `log.md`, trust tiers and OKF validation; what a table's concept records of its columns' values, a sketch of each (`sketches`) and a sample of each text column's short values (`samples`); and definitions: business terms computed by SQL over many tables, whose tables and columns are derived from that SQL. |
| `documents` | Statement documents turned into checked ledger facts: the reader of page text and OCR, locator, extractors, normalizer, checks, `checks.sql` assertions, ledger and pipeline. |
| `packs` | Loading and validating a domain pack, with typed sensitivity rules, and the redaction that keeps a pack's patterns out of every prompt (`redaction`). It holds no domain rules itself. |
| `retrieval` | An in-memory BM25 index and the search that ranks hits by status, trust and freshness. Retrieval is also a harness of steps over the bundle and a read-only source: the question's terms and literals (`terms`), the columns that hold a value it names (`lookup`), the links among concepts and the shortest join path between tables (`graph`), a compile-only check of a candidate query (`checker`), the forms a concept is shown in (`notes`) and the fill of a token budget by coverage per token (`budget`). `harness` drives them in a deterministic loop for one question and records every step; `steps` hands the same steps to an outside agent one call at a time, each answering with an excerpt that states its tokens and shows only what the caller may see. No vector store. See [retrieval](retrieval.md). |
| `build` | The builder: survey, draft, prove joins, sketch and sample values, publish, validate. Also `verify`, query-history shapes, and the ADK model that writes text. |
| `watch` | The watcher: classify changes, find dependents, route each change to the fact lane or the review lane, renew leases; and the publisher that pushes a reconcile's edits on a dated branch. |
| `server` | The eleven MCP tools (search, concept, related, metric, query and about, retrieval's whole harness as context, to be called first, and retrieval's own steps expand, values, joins and check, for an agent that drives retrieval itself), the access model, metric parameters, the grounding rule, the authenticators that name each caller (bearer token, IAP assertion with directory groups, or development), and the OAuth facade with its tokens. |
| `evaluation` | The harness, arms, judges, runners, question families, mutations, adversaries, statistics, the audits dual gold must pass, and the report. Also the bridge evaluation (`bridge`): with no model, whether definitions help retrieval find the columns a corpus's held-out questions read; and, with the agent model, whether the SQL it then writes through each arm returns the gold rows (`bridge.solving`, with the shared context, read-only execution, renamed copies, the reply memo, the determinism check and the accuracy report beside it). |
| `evolve` | Classifies failed development trials and proposes the kind of bundle edit that would fix each. |
| `release` | The gate that admits a release, the plan of exact deploy commands, the deployer, and the archive that keeps evaluation runs in Cloud Storage. |
| `cli` | The composition root: the `groundwork` command and its thirteen sub-commands (`main`), the factories that choose every implementation (`wiring`), the mutation self-test's local servers over a copy of the bundle (`selftest`), the product smoke run over those servers (`smoke`), and the evidence file the gate reads (`evidence`). |

## Layers

A chapter imports only from chapters below it. `core` imports nothing else from Groundwork. import-linter enforces this in CI.

```
cli
settings
evolve      release
server      evaluation
retrieval   watch       build
bundle      sources     documents   credentials   packs
core
```

Chapters on the same line may not import each other. For example, `server` and `evaluation` are independent, so the harness reaches the server only over MCP, as any client would.

## Seams

A seam is a structural Protocol in `groundwork/core/seams.py`. Implementations do not inherit from it. Each seam has a conformance suite in `tests/conformance` that every implementation passes. There are eleven seams.

| Seam | Contract in one line | Implementations |
|---|---|---|
| `Source` | Survey metadata only; query read-only with the caller's credentials; authorize with the caller's credentials. | `sources.bigquery.Bigquery`, `sources.logs.Logs`, `sources.storage.Storage`, `sources.xbrl.Xbrl`, `sources.sqlite.Sqlite` |
| `Sketcher` | Summarize each column's values at most once, deterministically; never a sensitive column or a restricted asset. | `sources.sqlite.Sqlite` |
| `Sampler` | Read at most `limit` distinct, sorted text values of at most 60 characters per text column, deterministically; never a sensitive column or a restricted asset. | `sources.sqlite.Sqlite`, `sources.bigquery.Bigquery` |
| `Writer` | Return text only, never execute; match a schema when given one. | `build.model.Model` (Google ADK) |
| `Extractor` | Every figure carries its page and the value exactly as printed. | `documents.extractors.gemini.Gemini`, `documentai.Documentai`, `bigquery.Bigquery` |
| `Judge` | A pure function of trial and answer; no model consulted. | `evaluation.judges`: `access`, `attestation`, `budget`, `extraction`, `grounding`, `number`, `ranking`, `refusal`, `rows`, `schema`, `sets` |
| `Arm` | Same agent model and tool contract; only the meaning layer differs. | `evaluation.arms.full.Full`, `stripped.Stripped`, `managed.Managed` |
| `Runner` | Trials run in isolation; the same shard gives the same results. | `evaluation.runners.local.Local`, `cloud.Cloud` |
| `Credentials` | Never a write scope; issued per request; never shared between principals. | `credentials.service.Service`, `group.Group`, `user.User` |
| `Mutation` | Returns a changed copy; the input is untouched; the result stays valid OKF. | `evaluation.mutations`: `attester`, `description`, `join`, `scale`, `visibility` |
| `Adversary` | Every question it writes carries its expected outcome, known by construction. | `evaluation.adversaries`: `absence`, `injection`, `intruder`, `needle` |

`Writer` has one implementation today. The seam exists because build, evolve and the agents all need a model, and the ADK adapter is the only one written.

A few smaller protocols live inside chapters, not in `core`: the platform `Client` in each source (so tests pass a fake), and the vault's `Store` and `Cipher`. They are adapters, not seams, and have no conformance suite.

## Definitions

A concept bound to one asset names it in `x-groundwork-binding`. A business term usually reads more than one table, so it is a definition instead: an `Attested Computation` whose computation SQL is the source of truth. The tables and columns it reads, and the part each column plays, are derived from that SQL by its lineage (`bundle.definition.derive`) and recorded under `x-groundwork-lineage`, so the file stays valid OKF and a reader without the source's schema still knows what the term reads. Nothing in the record is written by hand: when the SQL changes, the record is derived again.

```yaml
---
type: Attested Computation
title: Spend by segment
description: Completed order value, by customer segment.
runtime: sqlite                 # the SQL dialect: bigquery or sqlite
computation: spend.sql          # a file beside the concept, or inline SQL
status: draft
x-groundwork-lineage:
  source: shop                  # the source the SQL was traced against
  tables:
  - customers
  - orders
  columns:                      # every column read, in any part
  - customers.id
  - customers.segment
  - orders.amount
  - orders.customer
  - orders.status
  projected:                    # then one list per part a column plays:
  - customers.segment           # projected, filtered, joined, grouped,
  - orders.amount               # aggregated and ordered; a part no
  filtered:                     # column plays is left out
  - orders.status
  joined:
  - customers.id
  - orders.customer
  grouped:
  - customers.segment
  aggregated:
  - orders.amount
---
```

Every list is sorted, and a column is `<table>.<column>` as the source spells both. The build records the lineage of every definition it drafts from query history. The watcher reads a definition's SQL in the dialect its `runtime` names; when that SQL cannot be traced or read, the recorded lineage stands in, so dropping or retyping a column finds every definition that reads it. Reading a concept file and writing it back unchanged returns the same text, byte for byte.

### Discovered definitions

Two build steps find definitions with no model, and each source switches them on by itself with `discover` (see [configuration](configuration.md)).

- **Mining** (`build.mining`) reads past questions with their SQL and evidence. `build.units` lifts the reusable units out of each statement's lineage: the subset a filter selects, the path the joins walk, the ratio, bucket or arithmetic an output derives, and the aggregate it takes at a grain. Each unit is rewritten as one canonical query, each comparison reading its column first and the conditions under each AND and OR sorted, so the same unit in two statements is the same unit. Identical units are grouped; a group's support is how many distinct past queries use it, a query asked twice counted once. Each group is named by the phrases of the questions and evidence that used it. Evidence that defines a term in words that name the unit's columns or literals ("active customers refers to status = 1") weighs most, and the phrase it defines becomes a term of the unit. A unit one query alone uses is one person's choice, as likely noise as knowledge, so mining admits a unit as a definition only when at least two distinct past queries use it, or when the data dictionary confirms it: the description of a column it reads holds a word of a term evidence defines it as, one the names of its tables and columns do not. A value code of one column, such as `status = 1`, is never admitted: a filter value belongs to its column, not to a concept of its own.
- **The dictionary step** (`build.dictionary`) needs no history. Coded values in a column's description ("1 = active, 0 = inactive") become one subset each, checked against a profile of the column; a column named like a flag becomes the subset where it is set, when a profile shows it holds exactly its two values; and the keys the joins step declared or proved become paths of one and two steps.

`build.discovery` writes each distinct unit once, as a draft definition under `definitions/<source>/`: the best phrase is the title, the next ones the tags, the body cites how many past queries used it, and the computation is the unit's SQL with its lineage recorded as above. A phrase or term that names two different units is never settled by picking one: both are written, each lists the other under `x-groundwork-alternatives` and links to it, so retrieval's link walk reaches both. Alternatives are listed the best supported first, and a unit mining did not admit, a value code among them, is still listed, unlinked and with its support, under each definition that shares its words: competing expressions for one term are kept and ranked, never collapsed to one.

```yaml
x-groundwork-discovery:
  kind: subset                  # subset, path, ratio, bucket, arithmetic or aggregate
  origin: history               # or dictionary
  uses: 3                       # past queries that used it; 0 from the dictionary
  support: 2                    # distinct past queries among them
  phrase: active customers      # the title phrase
  terms:                        # what evidence or the dictionary defines it as
  - active customers
x-groundwork-alternatives:      # only when its words also name another unit
- definitions/shop/active-customers-2
```

A value a past query filtered on belongs to its column more than to a concept of its own. So every unit mining finds, admitted or not, is also listed under `# Past uses` in the concept of each table whose columns it reads, with its title phrase and its support in brackets, the best supported first and at most six so the table's concept stays small, and its title phrase joins that concept's tags: a question that touches the column then finds the table with its values, whether or not the unit stands as a definition.

Units that read a sensitive column or a restricted asset are never written, and the packs' redaction patterns are applied to questions, evidence and descriptions before any phrase is taken from them.

## Where state lives

Services hold no state of their own, so any number of server instances can run behind a load balancer. Durable state lives in three places.

```
┌──────────────────────┐   ┌──────────────────────┐   ┌──────────────────────┐
│ Bundle (Git folder)  │   │ BigQuery             │   │ Vault                │
│                      │   │                      │   │                      │
│ concepts (*.md)      │   │ your data, in place  │   │ Firestore collection │
│ index.md, log.md     │   │ ledger dataset:      │   │ of refresh tokens,   │
│ metric SQL files     │   │   entities           │   │ each sealed with a   │
│ .groundwork/         │   │   documents          │   │ Cloud KMS key        │
│   state.json         │   │   facts              │   │                      │
│   (watch cursor)     │   │   statement (view)   │   │                      │
└──────────────────────┘   └──────────────────────┘   └──────────────────────┘
```

| Store | Holds | Written by |
|---|---|---|
| Bundle | Every concept, its trust events, bindings, fingerprints and leases; the dated history in `log.md`; the watcher's cursor in `.groundwork/state.json`, a dot path OKF ignores. | `build`, `verify`, `watch` |
| BigQuery | The data itself, never copied. The `ledger` dataset holds facts extracted from documents: append-only, with restatements as new rows. | `documents` (ledger loads only) |
| Vault | One encrypted Google refresh token per user, for user mode. Each ciphertext is bound to its principal's name. | `server` (OAuth callback) |

Some things sit beside these and are worth knowing about:

- **Spent authorization codes.** To make each OAuth code work once, the server claims the code's identifier in a Firestore collection (`server.codes`, in user mode). Records carry an expiry so a TTL policy can delete them once the code is dead.
- **Daily byte counts.** To hold each caller to `server.limits.budget`, the server adds the bytes each BigQuery call billed to that caller's UTC day in a Firestore collection (`server.spending`, in user mode and in group mode on Cloud Run; in memory otherwise). Records carry an expiry so a TTL policy can delete them a few days later.
- **Evaluation runs.** `evaluate` writes `runs/<timestamp>/` with the report and the evidence the gate reads. These are local files, kept as long as you keep them; with `evaluation.archive` they are also copied to Cloud Storage.
- **Watch branches.** With `watch.remote`, a reconcile's edits are pushed to the bundle repository on a `watch-<date>` branch, never to `main`, for a person to merge.
- **The image.** A release bakes the bundle into the container image at the commit the gate admitted. The running server reads the bundle from the image, not from Git.

Nothing else is stored: no vector index, no cache that outlives a process, no session state. The visibility cache in the server lives in memory for five minutes by default.

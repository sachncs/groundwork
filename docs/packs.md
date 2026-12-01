# Domain packs

A pack is how one system serves any industry. Every domain rule lives in a pack's files: the glossary, how to read documents, the arithmetic that must hold, certified metrics and what is sensitive. The core reads a pack through `groundwork/packs/pack.py` and holds no rules of its own.

Packs live under `packs/<name>/`. A project turns them on with `packs: [finance]` in `groundwork.yaml`.

What the commands do with a pack today:

| Part | Used by |
|---|---|
| `documents/<kind>/` | `extract`: the locator, normalizer and checks read the kind's rules, and `checks.sql` audits the loaded facts. |
| `glossary/`, `metrics/` | `build` publishes them into the bundle as written, each metric with its `.sql` and `.attest.sql`; a copy a person has verified is kept and the difference proposed. The server's `metric` tool runs a metric from the bundle. |
| `evaluation/` | `evaluate`, through `suites.select`: judges, adversaries and mutations. |
| `sensitivity.yaml` | `build`: `columns` mark matching columns sensitive and `restricted` marks matching assets restricted. Every command that sends text to a model: `patterns` redact it first, and `build` redacts the concepts it writes. `extract`: `policies` become BigQuery row access policies on the ledger. |

## The layout

```
packs/<name>/
  pack.yaml               required   name, version, sources, taxonomies
  glossary/*.md           required   OKF concepts for the domain's terms
  documents/<kind>/       optional   one folder per document kind
    schema.json                        what an extractor must return
    locate.yaml                        cues for finding the right pages
    normalize.yaml                     units, signs, periods, line mappings, identities
    checks.sql                         SQL assertions over loaded facts
  metrics/                optional   <metric>.md, <metric>.sql, <metric>.attest.sql
  evaluation/             required   judges.yaml, adversaries.yaml, mutations.yaml
  sensitivity.yaml        required   what must never enter the bundle or prompts
```

The loader checks the whole layout before anything uses the pack. A missing required piece, an unknown file or folder, or a malformed file raises `Invalid`. Every name in a pack is one lowercase word.

| File | Role | Checked |
|---|---|---|
| `pack.yaml` | Names the pack and the source kinds and taxonomies it expects. | Keys are `name`, `version`, `description`, `sources`, `taxonomies`; `name` and `version` are required; `name` equals the folder name. |
| `glossary/*.md` | One OKF concept per term. These are the definitions agents read. | Each file is a one-word `.md` with frontmatter that has `type` and `title`. The folder may not be empty. |
| `documents/<kind>/schema.json` | The JSON schema an extractor fills. | Valid JSON, a mapping. |
| `documents/<kind>/locate.yaml` | Header and label cues that find the relevant pages from the text layer, so extraction (paid per page) reads only those. | A mapping. |
| `documents/<kind>/normalize.yaml` | Units and their scales, sign conventions, period spans, label-to-line mappings, taxonomy elements, and the arithmetic identities between lines. | A mapping. |
| `documents/<kind>/checks.sql` | `ASSERT` statements over the facts one document loaded. | Not empty once comments are removed. All four files must be present, and nothing else. |
| `metrics/<m>.md` | The OKF concept of a certified metric. | `type: Attested Computation`; a `runtime`; `computation: <m>.sql`; `attester: {resource: <m>.attest.sql}`; declared `parameters` that exactly match the `@names` the SQL uses. |
| `metrics/<m>.sql` | The computation. | Present. |
| `metrics/<m>.attest.sql` | The attester: proves a result may be trusted. Returns one row; the result is attested only when every value is true. | Present; uses only declared parameters. |
| `evaluation/*.yaml` | Which judge scores which question tags; domain attack probes; domain defects. | Exactly the three files; each holds one list under its own key, every entry with a one-word `name`. |
| `sensitivity.yaml` | Column names and text patterns that must never enter the bundle or a prompt; restricted assets; row access policies. | Keys are `columns`, `patterns`, `restricted` and `policies`, each optional. `columns` is a list of non-empty text. Each `patterns` entry has exactly `name` (one word) and `regex`, which must compile and must not match empty text. Each `restricted` entry has exactly `asset` and `reason`, both non-empty text. Each `policies` entry has exactly `name` and `readers` (one word each), `table` (`dataset.table`, one word each) and `filter` (one condition, no `;`); policy names are unique. |

## Worked example: the finance pack

`packs/finance` covers profit and loss lines across entities, periods and bases, from XBRL filings and statement documents.

### Glossary: PAT and PBT

The glossary is where meaning lives. Each term states exactly what it is and what it is not.

- **PAT** (`glossary/pat.md`) is profit or loss for the period: PBT less tax expense, plus discontinued operations where reported. It is the total *before* the split between owners and non-controlling interests, and it *excludes* other comprehensive income. Every PAT value is standalone or consolidated; a question must name the basis, and there is no default.
- **PBT** (`glossary/pbt.md`) is profit before tax, stated after exceptional items.
- **Owners** (`glossary/owners.md`) is the owners' share of consolidated PAT. The concept says in bold that it is not PAT, because confusing the two is a common mistake.

Each term lists its Ind AS and IFRS elements, so a line maps to the same meaning across taxonomies. The glossary also records what is still open: which consolidated line PAT means in some formats is for the finance owner to settle.

### Metrics: PAT and PBT aggregates

`metrics/pat.md` and `metrics/pbt.md` sum a line across entities for one period, basis and currency, from validated ledger facts. Each takes five required parameters: `entities`, `end`, `span`, `basis`, `currency`. The values are bound as query parameters, never written into the SQL.

The attester (`pat.attest.sql`) passes only when:

1. every requested entity has a value, and its latest fact is `validated`, not held for review;
2. the call uses one basis, and every input fact has it;
3. for a consolidated sum, no requested entity is a parent of another, directly or through intermediate holdings, so a subsidiary is never counted twice.

Values in different currencies are never summed. The `metric` tool runs the computation, then the attester, both as the caller, and reports `attested: true` only when the attester passed for that execution.

### Unit scales

Indian statements print figures "in lakhs" or "in crores"; others in thousands or millions. `normalize.yaml` declares the scale of each unit and the aliases printers use:

```yaml
units:
  units: 1
  thousands: 1000
  lakhs: 100000
  millions: 1000000
  crores: 10000000
aliases: {lac: lakhs, lacs: lakhs, mn: millions, cr: crores}
signs: {parentheses: negative, dashes: zero}
```

The normalizer parses the printed text (commas, parentheses as negatives, dashes as zero), applies the scale named by the page's unit header, maps the printed label to a canonical line and element, and reads the period from the column heading. A fact whose unit header names no unit the pack knows is held for review, since its value could not be scaled.

### The checks

Every fact is checked before it is trusted. A fact that fails any check is stored with status `review` and its reasons; it is never loaded as good.

| Check | Rule | Declared in |
|---|---|---|
| V1 | The printed text is on the cited page and parses to the value after scaling. | Code (provenance) |
| V2 | pbt − tax (+ discontinued) = pat, within one unit of the reported scale. | `identities` in `normalize.yaml` |
| V3 | owners + minority = pat. | `identities` |
| V4 | pbt = profit before exceptional items + exceptional items (+ associates). | `identities` |
| V5 | Four quarters sum to the full year, unless one is a derived balancing figure. | Code |
| V6 | A value differs from an earlier filing's: a restatement. | Code |
| V7 | A value differs from the XBRL filing's. | Code |

V2 to V4 are declared as data, so the same code checks any industry's arithmetic:

```yaml
identities:
  - name: V2
    total: pat
    parts: {pbt: 1, tax: -1}
    optional: {discontinued: 1}
```

`checks.sql` restates V2 to V5 as BigQuery `ASSERT` statements over the facts one document loaded. `extract` runs it after every document's facts load: each statement's query runs on its own with `@document` set to the document's digest, and every fact a returned row names (or every validated fact, for a row that names none) is loaded again as `review` with the assertion's message as its reason.

V7 runs when the collection's `documents.<name>.xbrl` names an `xbrl` source: the entity's filed facts are fetched once per document and each value compared with the filing's.

### Evaluation

`evaluation/judges.yaml` maps question tags to judges, `adversaries.yaml` describes domain probes (a fifth quarter, a look-alike entity, a missing basis), and `mutations.yaml` describes domain defects (lakhs for crores, swapped bases). The loader validates them. The harness's judges, adversaries and mutations are code. Every judge name in `judges.yaml` is a judge the code provides. An adversary or mutation entry with a `by` key is run by the code adversary or mutation it names; one without `by` describes the domain's intent for people. `suites.select` checks these names and raises `Invalid` for unknown ones. `evaluate` calls it for every loaded pack: the judges it picks are given to the harness, the `by` adversaries join the adversarial pool, and the `by` mutations join the self-test.

### Sensitivity

`sensitivity.yaml` says what must never enter the bundle or a prompt. Every key is optional.

```yaml
columns: [pan, account, ifsc, aadhaar, salary]
patterns:
  - {name: pan, regex: "[A-Z]{5}[0-9]{4}[A-Z]"}
restricted:
  - {asset: "*.ledger.facts", reason: rows of entities whose statements are unpublished}
policies:
  - name: published
    table: ledger.facts
    filter: "entity IN (SELECT entity FROM `ledger.entities` WHERE published)"
    readers: analysts
  - {name: unpublished, table: ledger.facts, filter: "TRUE", readers: auditors}
```

| Key | Applied by | Effect |
|---|---|---|
| `columns` | `build` | A column whose name matches one, as a whole, as its last dotted part, or as one of its words, is treated as sensitive in drafts and join proofs even when BigQuery did not tag it. |
| `patterns` | every writer the commands build, and `build`'s output | Each match is replaced with `[redacted:<name>]` before the text reaches a model: drafting prompts, query-history shapes and the pages the `gemini` extractor sends. The command line wraps every writer it builds in `redaction.Writer`, the one choke point. `build` also redacts the title, description, body and tags of every concept it drafts before writing it, so the bundle never holds a match either. |
| `restricted` | `build` | An asset whose name matches the glob (case ignored) is treated as restricted, exactly like a table with a row access policy: it is described by its structure only, its profile reports no row count, no value is read from it and join proofs never sample it. The binding's fingerprint stays the source's own. |
| `policies` | `extract` | Each becomes `CREATE OR REPLACE ROW ACCESS POLICY <name> ON <table> GRANT TO (<readers>) FILTER USING (<filter>)`, run by the ledger's `create` before the collection is read. `readers` in the pack is a role; `documents.<name>.readers.<role>` in `groundwork.yaml` lists the `group:` and `user:` principals who hold it, so a pack never names people. A role with no reader stops `extract`. |

Once a table has any row access policy, BigQuery shows each principal only the rows some policy grants them, and nothing to a principal no policy names. The finance pack therefore grants analysts the facts of entities whose `ledger.entities.published` is true, and auditors every row. The ledger's `create` adds the `published BOOL` column to `ledger.entities`; who fills it is up to you.

## The proof: the retail pack

`packs/retail` is deliberately small: one term, one metric, no documents.

```
packs/retail/
  pack.yaml               name: retail, sources: [bigquery], taxonomies: []
  glossary/revenue.md     net revenue: completed orders less refunds, no sales tax
  metrics/revenue.md      parameters: stores, start, end, currency
  metrics/revenue.sql     SUM(completed) − SUM(refunded) in one currency
  metrics/revenue.attest.sql  every order has a known status and the currency
  evaluation/…            number judge on [revenue]; a "gross" mutation; a refunds probe
  sensitivity.yaml        email, phone, card, address; a card-number pattern
```

It loads, validates and serves through exactly the same code as finance. Nothing in the build, bundle, retrieval or server chapters branches on an industry. That is the point of packs: serving a new industry is a folder of files, not a change to the core.

Two parts of the code are still shaped by finance, and you should know them:

- **Evaluation's synthetic universe.** The construction oracles, the universe generator, the metamorphic relations and the `scale` mutation are written for financial statements. A retail project gets the generic judges, arms, adversaries and statistics, but its synthetic questions use the `dual` placeholder, which never gates, until a retail universe is written.
- **The ledger.** Document facts have a basis (standalone or consolidated) and a reporting period with spans such as `Q` and `FY`, and checks V5 to V7 assume them. A document kind whose figures are not periodic statements would need ledger and check code.

## Writing a pack

1. Create `packs/<name>/` with `pack.yaml`, naming the source kinds you rely on.
2. Write a glossary concept for every term people confuse. Say what the term is *not*.
3. For each metric, write the concept, the computation and an attester that fails loudly when the inputs cannot be trusted. Declare every parameter; the loader rejects a mismatch.
4. If you read documents, add a folder per kind with the four files. Put every unit, sign rule, period cue, line mapping and identity in `normalize.yaml`.
5. Fill `evaluation/` and `sensitivity.yaml`. Give each policy role readers in `documents.<name>.readers`.
6. Add the pack to `packs:` in `groundwork.yaml` and run `uv run python -m tools.lint.names` to check the names.
7. Run `groundwork build`: it publishes the glossary and metrics into the bundle. `verify` them once a person has reviewed them.

## What still needs code

A pack can only configure what the core already does. Two kinds of change need code:

| Change | Why | Where |
|---|---|---|
| **A new kind of source** | A source must survey, fingerprint, profile, authorize and query a platform, which is platform code. | A module under `groundwork/sources/` that satisfies the `Source` seam and passes `tests/conformance/sources.py`, registered under the `groundwork.sources` entry point in `pyproject.toml`. |
| **A new kind of judge** | A judge is a pure function over a trial and an answer. Scoring a new answer shape needs a new function. | A module under `groundwork/evaluation/judges/` that satisfies the `Judge` seam and passes `tests/conformance/judges.py`. |

The same holds for a new extractor, arm, runner, mutation or adversary: each is a seam with a conformance suite. A new unit, line, identity, metric, glossary term or locate cue never needs code.

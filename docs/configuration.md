# Configuration

Groundwork reads one file, `groundwork.yaml`. `groundwork init` writes a starter copy that loads as written. The schema lives in `groundwork/settings/config.py`; the CLI reads it in `groundwork/cli/wiring.py`. This page follows both, key by key.

## Rules that apply everywhere

- **Every key is one word.** Nesting carries context: `server.limits.rows`, not `max_rows`.
- **Unknown keys are errors.** Every block rejects keys it does not know, so a typo fails loudly instead of being ignored.
- **Durations** are a whole count and one unit: `s`, `m`, `h`, `d` or `w`. For example `300s`, `24h`, `7d`.
- **Words** (marked *word* below) must match `^[a-z]+$`: lowercase letters only.
- `load()` reports every problem as one `Invalid` error naming the file. The CLI exits with code 2 on it.

### Secrets are referenced by name, never written

The file never holds a key, password, client secret or token. A key that needs a secret (marked *reference* below) holds the *name* of where the secret lives, in one of two forms:

| Form | Pattern | Example |
|---|---|---|
| An environment variable | `^[A-Z][A-Z0-9_]*$` | `GROUNDWORK_SECRET` |
| A Secret Manager resource | `projects/<project>/secrets/<name>`, optionally `/versions/<version>` | `projects/acme/secrets/signing` |

Anything else is rejected at load time, because it might be the secret itself. The CLI reads the value only when a command needs it. A Secret Manager reference without a version reads the latest one, and needs the Secret Manager client library installed.

## Top level

| Key | Type | Default | Rule |
|---|---|---|---|
| `version` | text | none | Required. The configuration format version, such as `"0.5"`. |
| `bundle` | block | see below | |
| `models` | block | see below | |
| `sources` | list of blocks | `[]` | Source names must be unique. |
| `packs` | list of *word* | `[]` | Domain packs to load from `packs/`, such as `[finance]`. |
| `documents` | map of *word* to block | `{}` | Document collections, by one-word name. |
| `server` | block | see below | |
| `watch` | block | see below | |
| `evaluation` | block | see below | |
| `access` | block | see below | |
| `deploy` | block | absent | Optional. `groundwork deploy` requires it. |

## `bundle`

| Key | Type | Default | Rule |
|---|---|---|---|
| `path` | text | `./bundle` | The OKF folder, kept in Git. It is also the folder a release bakes into the image. |
| `okf` | text | `"0.3"` | The OKF version. |
| `producer` | text | `groundwork` | Named in generated events. |

## `models`

| Key | Type | Default | Rule |
|---|---|---|---|
| `builder` | model block | `{provider: gemini, model: gemini-x}` | Drafts concepts in build; also the model of the `bigquery` extractor. |
| `agent` | model block | `{provider: gemini, model: gemini-x}` | The subject agent in evaluation only. |
| `temperature` | number | `0.0` | Between 0 and 2. |
| `egress` | `deny` or `allow` | `deny` | With `deny`, every provider must be `gemini` or `claude`, which run on Vertex. |

A model block:

| Key | Type | Default | Rule |
|---|---|---|---|
| `provider` | *word* | `gemini` | `gemini` or `claude` stay on Vertex. `anthropic` and `litellm` leave Google Cloud and need `egress: allow`. |
| `model` | text | `gemini-x` | The model identifier. `gemini-x` is a placeholder; set a real one. |

## `sources[]`

Each entry is one source. Each kind uses only its own keys; the others keep their defaults.

| Key | Type | Default | Used by | Rule |
|---|---|---|---|---|
| `name` | *word* | none | all | Required. Unique across sources. |
| `kind` | *word* | none | all | Required. `bigquery`, `logs` or `storage`. |
| `projects` | list of text | `[]` | bigquery | Exactly one project, or the CLI refuses the source. |
| `datasets` | list of text | `[]` | bigquery | Datasets to survey. |
| `history` | block | see below | bigquery | Query history, off by default. |
| `project` | text | none | logs | Required for logs. The project whose logs are read. |
| `logs` | list of text | `[]` | logs | Log names to bind. Empty binds every log. |
| `bucket` | text | none | storage | The bucket that relative prefixes sit in. |
| `prefixes` | list of text | `[]` | storage | Prefixes to bind: full `gs://` URIs, or paths under `bucket`. Queries may not leave them. |

An `xbrl` source exists in the code and is registered as a plugin, but it cannot be configured from `groundwork.yaml` yet: the CLI refuses that kind.

### `sources[].history`

| Key | Type | Default | Rule |
|---|---|---|---|
| `enabled` | true/false | `false` | Opt in to reading literal-stripped query history. |
| `days` | whole number | `90` | Greater than 0. |

## `documents.<name>`

A collection named after a pack's document kind, or its plural (`statements` for `statement`), is read as that kind. Otherwise the packs must define exactly one kind.

| Key | Type | Default | Rule |
|---|---|---|---|
| `bucket` | text | none | Required. Where the documents live, such as `gs://acme/statements/`. |
| `prefer` | `xbrl` or `pdf` | `xbrl` | Prefer filed facts, or read pages. |
| `extractor` | text | `""` | `gemini`, `documentai` or `bigquery`. Any other value fails when the collection is used. |
| `dataset` | text | `""` | The BigQuery dataset facts are loaded into. A `project.dataset` form bills the ledger to that project. |
| `processor` | text | `""` | The Document AI Form Parser's resource name. Required by `documentai`. |
| `table` | text | `""` | The BigQuery object table over the bucket. Required by `bigquery`. |
| `connection` | text | `""` | The BigQuery connection to the model. Required by `bigquery`. |

## `server`

| Key | Type | Default | Rule |
|---|---|---|---|
| `transport` | `streamable-http` or `stdio` | `streamable-http` | The server accepts only `streamable-http`, because only HTTP carries the bearer token each call is authorized by. `stdio` passes validation but `serve` refuses it. |
| `expose` | true/false | `true` | `false` serves meaning only: every data call is refused, while visibility still asks each source as the caller. |
| `trust` | block | see below | |
| `limits` | block | see below | |
| `url` | text | none | The server's public base URL, the OAuth issuer. Required by `serve` and by `evaluate`. |
| `redirects` | list of text | `[]` | Client redirect URIs allowed besides loopback addresses. |
| `secret` | *reference* | none | The token signing key, at least 32 bytes. Required by `serve`. |
| `google` | block | see below | The server's own Google OAuth client. |
| `vault` | block | see below | Where users' refresh tokens are kept, in user mode. |
| `codes` | *word* | `codes` | The Firestore collection that records spent authorization codes, in user mode. |

### `server.trust`

| Key | Type | Default | Rule |
|---|---|---|---|
| `strict` | true/false | `false` | Meant to serve only human-reviewed concepts. |

### `server.limits`

The caps every data call obeys. All must be greater than 0.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `rows` | whole number | `100` | Rows returned to a caller. |
| `bytes` | whole number | `10737418240` (10 GiB) | Bytes one query may bill. |
| `window` | duration | `24h` | Longest time window of a log query. |
| `entries` | whole number | `500` | Log entries returned. |
| `size` | whole number | `1048576` (1 MiB) | Bytes read from one stored object. |

### `server.google`

| Key | Type | Default | Rule |
|---|---|---|---|
| `client` | *reference* | none | Where the OAuth client ID is kept. Required in user mode. |
| `secret` | *reference* | none | Where the OAuth client secret is kept. Required in user mode. |

### `server.vault`

| Key | Type | Default | Rule |
|---|---|---|---|
| `collection` | *word* | `tokens` | The Firestore collection of sealed tokens. |
| `key` | text | none | The Cloud KMS key's resource name. Required in user mode. |

Firestore collections live in `deploy.project` when a deploy block exists, else the default project.

## `watch`

| Key | Type | Default | Rule |
|---|---|---|---|
| `schedule` | map of source name to schedule | `{default: daily}` | `default` covers every source not named. A schedule is `hourly`, `daily`, `weekly` or a five-field cron line in UTC. Checked when a release is planned, not when the file loads. |
| `lease` | duration | `7d` | How long a concept stays fresh after a reconcile confirms it. |
| `merge` | `none` or `facts` | `none` | What is merged without review. |
| `retention` | duration | `30d` | How long reconcile reports are kept. |

## `evaluation`

| Key | Type | Default | Rule |
|---|---|---|---|
| `plan` | text | `questions/plan.yaml` | The evaluation plan file. `evaluate --plan` overrides it. |
| `questions` | text | `questions/families.yaml` | The families file, when the plan's synthetic pool names none. |
| `real` | text | none | A file of real users' questions. |
| `split` | block | see below | |
| `runs` | whole number | `3` | Greater than 0. |
| `arms` | list of *word* | `[full, stripped, managed]` | |
| `limits` | block | see below | |
| `endpoints` | map of *word* to text | `{}` | The MCP endpoint each arm's agent calls. `full` defaults to `server.url` + `/mcp`; `stripped` must be set. |
| `managed` | text | none | The managed arm's data agent: `projects/…/locations/…/dataAgents/…`. Required by the `managed` arm. |
| `identities` | map of *word* to identity | `{}` | Test identities, by the name questions use. `default` serves questions that name none. |

An identity:

| Key | Type | Default | Rule |
|---|---|---|---|
| `name` | text | none | Required. The account email the identity acts as. |
| `groups` | list of text | `[]` | The groups it belongs to. |

A question naming an identity that is not configured fails. Without a `default`, unnamed questions run as `evaluator`.

### `evaluation.split`

| Key | Type | Default | Rule |
|---|---|---|---|
| `holdout` | number | `0.3` | Between 0 and 1. |
| `seed` | whole number | `7` | The seed for generated questions and for the statistics. |

### `evaluation.limits`

| Key | Type | Default | Rule |
|---|---|---|---|
| `bytes` | whole number | `1073741824` (1 GiB) | Greater than 0. |

## `access`

| Key | Type | Default | Rule |
|---|---|---|---|
| `mode` | `user`, `group` or `service` | `user` | Who data calls run as. `service` is for development and evaluation only; deploy refuses it. |
| `visibility` | text | `iam` | How concept visibility is decided. |
| `cache` | duration | `300s` | How long a visibility decision is reused. |
| `sensitive` | list of text | `[]` | Columns whose values never enter the bundle. |
| `groups` | map of group to service account | `{}` | Required and non-empty when `mode` is `group`. |

## `deploy`

Optional. `groundwork deploy` refuses a file without it, and refuses `access.mode: service`.

| Key | Type | Default | Rule |
|---|---|---|---|
| `target` | `cloudrun` | `cloudrun` | The only target. |
| `project` | text | none | Required. The Google Cloud project. |
| `region` | text | none | Required. |
| `account` | text | none | Required. The service account the service and job run as. |
| `scheduler` | text | none | The account Cloud Scheduler runs the job as. Required by `deploy`. |
| `number` | digits | `""` | The project number. Needed for IAP. |
| `instances` | whole number | `10` | The most instances the service may scale to. Greater than 0. |
| `groups` | list of text | `[]` | Group emails granted access in group mode. Each must contain `@`. Must be empty in user mode. |
| `service` | text | `groundwork` | The Cloud Run service's name. |
| `job` | text | `groundwork-job` | The Cloud Run job's name. |
| `image` | text | `<region>-docker.pkg.dev/<project>/groundwork/groundwork` | The untagged image repository. The commit becomes the tag. |
| `auth` | `oauth`, `iap` or `invoker` | by mode | `oauth` in user mode; in group mode `iap` when `number` is set, else `invoker`. |
| `gate` | block | see below | |

### `deploy.gate`

| Key | Type | Default | Rule |
|---|---|---|---|
| `holdout` | true/false | `true` | Require the holdout rules to pass. |
| `access` | true/false | `true` | Require every authorization case to pass. |
| `refusal` | block | see below | |

### `deploy.gate.refusal`

| Key | Type | Default | Rule |
|---|---|---|---|
| `accuracy` | number | `0.9` | The least share of holdout questions expecting refusal that the product must decline. Between 0 and 1. |
| `wrong` | number | `0.05` | The most share of answerable holdout questions it may decline. Between 0 and 1. |

## Keys the code does not act on yet

These keys load and validate, but no command reads them today. Setting them changes nothing until the code does.

| Key | Note |
|---|---|
| `bundle.okf` | Concepts are written with OKF version 0.3 regardless. |
| `documents.<name>.prefer` | |
| `server.trust.strict` | Search orders by trust but serves every visible concept. |
| `access.visibility`, `access.sensitive` | Visibility is always decided by the sources; column sensitivity comes from BigQuery policy tags. |
| `watch.lease`, `watch.merge`, `watch.retention` | The watcher uses a fixed seven-day lease and always applies the fact lane. |
| `evaluation.real`, `evaluation.runs`, `evaluation.arms`, `evaluation.limits`, `evaluation.split.holdout` | `evaluate` takes runs and arms from the plan file and the holdout share from the families file. |

## A complete example

A group-mode deployment with one warehouse, logs and a statements collection.

```yaml
version: "0.5"

bundle:
  path: ./bundle
  okf: "0.3"
  producer: groundwork

models:
  builder: {provider: gemini, model: gemini-x}
  agent: {provider: gemini, model: gemini-x}
  temperature: 0
  egress: deny

sources:
  - name: warehouse
    kind: bigquery
    projects: [acme]
    datasets: [sales, ledger]
    history: {enabled: false, days: 90}
  - name: requests
    kind: logs
    project: acme
    logs: [requests]
  - name: files
    kind: storage
    bucket: acme-raw
    prefixes: [raw/]

packs: [finance]

documents:
  statements:
    bucket: gs://acme-statements/
    prefer: pdf
    extractor: documentai
    processor: projects/acme/locations/us/processors/0123456789
    dataset: acme.ledger

server:
  transport: streamable-http
  expose: true
  trust: {strict: false}
  limits:
    rows: 100
    bytes: 10737418240
    window: 24h
    entries: 500
    size: 1048576
  url: https://mcp.acme.example
  redirects: []
  secret: projects/acme/secrets/signing
  google: {client: GROUNDWORK_CLIENT, secret: projects/acme/secrets/oauth}
  vault:
    collection: tokens
    key: projects/acme/locations/global/keyRings/gw/cryptoKeys/tokens
  codes: codes

watch:
  schedule: {default: daily, requests: hourly}
  lease: 7d
  merge: none
  retention: 30d

evaluation:
  plan: questions/plan.yaml
  questions: questions/families.yaml
  split: {holdout: 0.3, seed: 7}
  runs: 3
  arms: [full, stripped]
  limits: {bytes: 1073741824}
  endpoints:
    stripped: https://mcp-stripped.acme.example/mcp
  identities:
    default: {name: tester@acme.example, groups: [analysts]}
    restricted: {name: outsider@acme.example}

access:
  mode: group
  visibility: iam
  cache: 300s
  sensitive: []
  groups:
    analysts: analysts-reader@acme.iam.gserviceaccount.com

deploy:
  target: cloudrun
  project: acme
  region: us-central1
  account: groundwork@acme.iam.gserviceaccount.com
  scheduler: scheduler@acme.iam.gserviceaccount.com
  number: "123456789012"
  instances: 10
  groups: [analysts@acme.example]
  service: groundwork
  job: groundwork-job
  gate:
    holdout: true
    access: true
    refusal: {accuracy: 0.9, wrong: 0.05}
```

## The evaluation plan file

`evaluation.plan` points to a second file that the harness reads. It follows the same rules: one-word keys, unknown keys rejected. See [evaluation](evaluation.md#the-plan-file) for its keys.

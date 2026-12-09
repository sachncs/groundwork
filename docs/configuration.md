# Configuration

Groundwork reads one file, `groundwork.yaml`. `groundwork init` writes a starter copy that loads as written. The schema lives in `groundwork/settings/config.py`; the CLI reads it in `groundwork/cli/wiring.py`. This page follows both, key by key.

## Rules that apply everywhere

- **Every key is one word.** Nesting carries context: `server.limits.rows`, not `max_rows`.
- **Unknown keys are errors.** Every block rejects keys it does not know, so a typo fails loudly instead of being ignored.
- **Every key is read.** No key loads only to be ignored: each one below is acted on by the command named in its rule. `tests/cli/keys.py` walks the schema and fails when a field is referenced nowhere in the code.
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
| `version` | text | none | Required. The configuration format version; `"0.5"` is the only one this code reads. Quote it. |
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
| `producer` | text | `groundwork` | Named in generated events. |

Concepts are written with OKF version 0.3; it is not configurable.

## `models`

| Key | Type | Default | Rule |
|---|---|---|---|
| `builder` | model block | `{provider: gemini, model: gemini-x}` | Drafts concepts in build; reads pages for the `gemini` extractor; the model of the `bigquery` extractor. |
| `agent` | model block | `{provider: gemini, model: gemini-x}` | The subject agent of the `full` and `stripped` arms and of `smoke`, at `temperature`, on its own provider; and the model that writes SQL in `solve`. Evaluation only. |
| `paraphraser` | model block | none | Rewords generated questions in `evaluate`; code keeps a variant only when it passes the checks in [evaluation](evaluation.md#agent-roles). |
| `synthesizer` | model block | none | Drafts the `dual` families' questions from a surveyed schema in `evaluate`. Needs `solvers`. |
| `solvers` | list of model blocks | `[]` | None, or exactly two with different `model` identifiers. Each writes SQL for a drafted question; the gold is the rows both agree on. |
| `triage` | model block | none | Explains each development failure in `evolve`, for people only. |
| `temperature` | number | `0.0` | Between 0 and 2. The sampling temperature of every model above. |
| `egress` | `deny` or `allow` | `deny` | With `deny`, every provider must be `gemini` or `claude`, which run on Vertex, unless the model is served on this machine (see below). |

A model block:

| Key | Type | Default | Rule |
|---|---|---|---|
| `provider` | *word* | `gemini` | `gemini` or `claude` stay on Vertex. `anthropic` and `litellm` leave Google Cloud and need `egress: allow`. `claude` and `anthropic` need the `anthropic` package and `litellm` the `litellm` package; the `agents` extra installs neither. |
| `model` | text | `gemini-x` | The model identifier. `gemini-x` is a placeholder; set a real one. |
| `endpoint` | text | none | The URL a `litellm` model is served at, such as `http://localhost:11434`. Unset, litellm's own default applies. Other providers ignore it. |
| `thinking` | `true` or `false` | none | Only for a `litellm` Ollama model: `false` sends Ollama `think: false`, so a thinking model answers at once instead of reasoning first. Unset, the model's default applies. Set for any other model, it is refused. |
| `window` | whole number | none | Only for a `litellm` Ollama model: the context window, in tokens, it is loaded with, sent as Ollama's `num_ctx`. Ollama's default is small and it silently drops the start of a longer prompt, so set it above your longest prompt. Set for any other model, it is refused. |
| `reply` | whole number | none | The most tokens one reply may hold, for any provider. It is sent as the request's maximum output tokens, which litellm passes to Ollama as `num_predict`, so a runaway generation stops instead of running until a timeout. Unset, the provider's default applies. |
| `deadline` | duration | none | The most time one call to the model may take, such as `300s`. litellm is given it as its own timeout, and the call is abandoned when it passes. The call then fails like any other model failure: a run records it and goes on. Unset, the call waits as long as the provider does. |

**A model on this machine is not egress.** A model served locally never sends a prompt off the machine, so `egress: deny` accepts exactly one kind of model outside Vertex: provider `litellm`, a `model` that starts with `ollama/` or `ollama_chat/`, and an `endpoint` that is either unset or a loopback address (`localhost`, `127.0.0.0/8` or `::1`, over `http` or `https`). Any other host, even one on your own network, is refused. Such a model's turns are pinned to that endpoint, or to `http://localhost:11434` when none is set, so an `OLLAMA_API_BASE` in the environment cannot redirect them, and litellm is told to read its price list from the package instead of fetching it.

```yaml
models:
  builder: {provider: litellm, model: ollama_chat/local-x}
  agent:
    provider: litellm
    model: ollama_chat/local-x
    endpoint: http://127.0.0.1:11434
    thinking: false
    window: 16384
    reply: 2048
    deadline: 300s
  egress: deny
```

## `sources[]`

Each entry is one source. Each kind uses only its own keys; the others keep their defaults.

| Key | Type | Default | Used by | Rule |
|---|---|---|---|---|
| `name` | *word* | none | all | Required. Unique across sources. |
| `kind` | *word* | none | all | Required. `bigquery`, `logs`, `storage`, `xbrl` or `sqlite`. |
| `projects` | list of text | `[]` | bigquery | Exactly one project, or the CLI refuses the source. |
| `datasets` | list of text | `[]` | bigquery | Datasets to survey. |
| `history` | block | see below | all | Query history, off by default. |
| `discover` | list of `history`, `dictionary` | `[]` | all | The steps that discover definitions with no model. `history` mines the past questions in `history.path`; `dictionary` proposes definitions from the data dictionary, value profiles and keys. Each is switched on by itself. |
| `sketch` | true/false | `false` | all | Record, at build, a sketch of every column's values in each table's concept: the row and null counts, how many distinct values there are with a hash of them all, the bounds of numbers and, for a column of few values, each value's short hash with its count. Watch sketches the table again when the concept's lease is due, and proposes a column whose values moved under an unchanged name as redefined. Only a source that can sketch (`sqlite`) does; sensitive columns and restricted tables never are. Sketching reads every value. |
| `samples` | true/false | `true` | all | Record, at build, up to 200 distinct values of at most 60 characters from each non-sensitive text column in each table's concept, under `x-groundwork-values`, so the server's `values` step finds the column that holds a value a question names without reading the source. Only a source that can sample (`sqlite`, `bigquery`) does; restricted tables never are, and a value a pack's pattern matches is dropped. BigQuery reads up to 50 columns of a table in one query, with `maximum_bytes_billed` set. `false` keeps data values out of the bundle; whoever can read the bundle can read them (see [security](security.md#sampled-values-in-the-bundle)). |
| `project` | text | none | logs | Required for logs. The project whose logs are read. |
| `logs` | list of text | `[]` | logs | Log names to bind. Empty binds every log. |
| `bucket` | text | none | storage | The bucket that relative prefixes sit in. |
| `prefixes` | list of text | `[]` | storage | Prefixes to bind: full `gs://` URIs, or paths under `bucket`. Queries may not leave them. |
| `entities` | list of text | `[]` | xbrl | Required. The reporting entities to bind, such as ten-digit CIKs. |
| `elements` | map of *word* to text | `{}` | xbrl | Required. The taxonomy element each canonical line (`pbt`, `tax`, `pat`, `owners`, `minority`) maps to, such as `{pat: "us-gaap:ProfitLoss"}`. |
| `url` | text | the SEC's companyfacts URL | xbrl | The `https://` URL template with an `{entity}` placeholder. By default `https://data.sec.gov/api/xbrl/companyfacts/CIK{entity}.json`. |
| `agent` | *reference* | none | xbrl | Required. Names where the User-Agent contact is kept, such as `GROUNDWORK_AGENT`; its value names the caller and a contact (`Acme Finance ops@acme.example`), which the SEC asks of automated clients. |
| `path` | text | none | sqlite | Required. The database file. Its data dictionary, when there is one, lies beside it as `descriptions/<table>.csv` with the columns `column`, `description` and `values`. |

An `xbrl` source is built through `Xbrl.build`. Building it reads the agent reference but makes no request; each survey, profile, query or fact read fetches the entity's filings over HTTPS.

A `sqlite` source opens its file read-only and runs each statement under an authorizer that admits reads only, so no statement can write. It has no per-caller grants: whoever may read the file may read every table, so bind it only to data every caller may see. A statement is interrupted after 30 seconds.

### `sources[].history`

| Key | Type | Default | Rule |
|---|---|---|---|
| `enabled` | true/false | `false` | BigQuery only. Opt in to reading literal-stripped query history, whose recurring shapes a model drafts as metrics. |
| `days` | whole number | `90` | Greater than 0. |
| `path` | text | none | A file of past questions with their SQL, mined when `discover` lists `history`, which then requires it. One JSON object per line with `sql` and, optionally, `question`, `evidence`, `database` and `split`. A line whose `split` is anything but `history` is held out and never read. |
| `database` | text | the sqlite file's name without its suffix | Only lines whose `database` is this, or that name none, are read. |

Discovered definitions are written as draft `Attested Computation` concepts under `definitions/<source>/`; see [Definitions](architecture.md#definitions).

## `documents.<name>`

A collection named after a pack's document kind, or its plural (`statements` for `statement`), is read as that kind. Otherwise the packs must define exactly one kind.

`extract` lists the collection's PDFs under `bucket` and reads each from Cloud Storage as the running identity (the job's worker account in production). Each PDF must lie in a folder named for its reporting entity, directly under the bucket path: `gs://acme/statements/<entity>/<file>.pdf`. A PDF elsewhere stops the run. Objects that do not end in `.pdf` are skipped. At most 10,000 objects are listed per run.

| Key | Type | Default | Rule |
|---|---|---|---|
| `bucket` | text | none | Required. Where the documents live, a `gs://` URI such as `gs://acme/statements/`. |
| `extractor` | text | `""` | `gemini`, `documentai` or `bigquery`. Any other value fails when the collection is used. `gemini` reads the page text `extract` read; it needs no other key. |
| `project` | text | none | The project the `ledger` dataset lives in and its queries bill. By default the BigQuery client's own. The dataset is always `ledger`. |
| `processor` | text | `""` | The Document AI Form Parser's resource name. Required by `documentai`. |
| `table` | text | `""` | The BigQuery object table over the bucket. Required by `bigquery`. |
| `connection` | text | `""` | The BigQuery connection to the model. Required by `bigquery`. |
| `ocr` | text | `""` | The Document AI Enterprise Document OCR processor's resource name. Pages without a text layer (scans) are sent to it; its region is read from the name (`…/locations/<region>/…`). Without it, a scanned page stops the run. |
| `xbrl` | *word* | none | The name of an `xbrl` source in `sources`. When set, each figure is compared with the entity's filed fact (check V7). Checked at load: it must name a source of kind `xbrl`. |
| `basis` | `standalone` or `consolidated` | `standalone` | The basis every document of the collection reports on. |
| `currency` | text | `""` | The ISO currency code the documents report in, such as `INR`. Required by `extract`. |
| `readers` | map of *word* to list of text | `{}` | Who holds each role a pack's row access policies grant, by role. Each entry is `group:<email>` or `user:<email>`; anything else fails at load. A pack names only the role, never the principals. A policy whose role has no reader here stops `extract`, since its rows would be granted to no one. |

Before reading a collection, `extract` creates the `ledger` tables and view if they are missing, adds the `published` column to an existing `ledger.entities`, and applies every loaded pack's row access policies (see [packs](packs.md#sensitivity)).

Every collection's facts are also audited by the pack's `checks.sql` after they load; see [packs](packs.md#the-checks).

## `server`

| Key | Type | Default | Rule |
|---|---|---|---|
| `transport` | `streamable-http` | `streamable-http` | The only transport, because only HTTP carries the headers each call is authorized by. Any other value fails at load. |
| `expose` | true/false | `true` | `false` serves meaning only: every data call is refused, while visibility still asks each source as the caller. |
| `limits` | block | see below | |
| `url` | text | none | The server's public base URL, the OAuth issuer. Required by `serve` and by `evaluate`. |
| `redirects` | list of text | `[]` | Client redirect URIs allowed besides loopback addresses. |
| `secret` | *reference* | none | The token signing key, at least 32 bytes. Required by `serve`. |
| `google` | block | see below | The server's own Google OAuth client. |
| `vault` | block | see below | Where users' refresh tokens are kept, in user mode. |
| `codes` | *word* | `codes` | The Firestore collection that records spent authorization codes, in user mode. |
| `spending` | *word* | `spending` | The Firestore collection that counts the bytes each caller's BigQuery calls billed, by UTC day, in user mode and in group mode on Cloud Run, so every instance holds a caller to one `limits.budget`. |
| `development` | block | see below | The one caller of every request, in service mode. |

### `server.limits`

The caps every data call obeys. All must be greater than 0, except `budget`, which may be 0.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `rows` | whole number | `100` | Rows returned to a caller. |
| `bytes` | whole number | `10737418240` (10 GiB) | Bytes one query may bill. |
| `budget` | whole number | `107374182400` (100 GiB) | Bytes one caller's BigQuery queries and metrics may bill in one UTC day, all together. A call that would pass it is refused before it runs. `0` sets no daily limit. Concurrent calls never bill past it together: each holds its bytes before it runs. In user mode, and in group mode on Cloud Run, the count is kept in the `server.spending` Firestore collection and shared by every instance; otherwise the server process counts alone. See [security](security.md#guardrails-on-every-data-call). |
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

### `server.development`

In service mode `serve` names one configured principal for every request. It refuses every request unless this block enables it, and the file is rejected if it is enabled in any other mode.

| Key | Type | Default | Rule |
|---|---|---|---|
| `principal` | text | none | The account email every request runs as. Required when `enabled`. |
| `enabled` | true/false | `false` | `true` to accept requests at all. Only with `access.mode: service`. |

### Who names the caller

`serve` chooses how each request's caller is named from `access.mode`:

| Mode | Authenticator | Caller comes from |
|---|---|---|
| `user` | Bearer over the OAuth authority | The server's own OAuth access token. The OAuth endpoints are served. |
| `group`, behind IAP (`deploy.auth: iap`, or `deploy.number` set with no `auth`) | IAP proxy | The `x-goog-iap-jwt-assertion` header, verified against IAP's public keys for the audience `/projects/<deploy.number>/locations/<deploy.region>/services/<deploy.service>`; groups from Cloud Identity. No OAuth endpoints are served. |
| `group`, behind `run.invoker` | Bearer over the OAuth authority | The server's own OAuth access token. |
| `service` | Development | `server.development.principal`, when enabled. |

## `watch`

| Key | Type | Default | Rule |
|---|---|---|---|
| `schedule` | map of source name to schedule | `{default: daily}` | `default` covers every source not named. A schedule is `hourly`, `daily`, `weekly` or a five-field cron line in UTC. Each becomes a Cloud Scheduler trigger. Checked when a release is planned, not when the file loads. |
| `remote` | text | none | The Git remote of the bundle's own repository, such as `https://github.com/acme/bundle.git`. When set, `watch` clones it into a working folder, reconciles the clone, and pushes the edits on a branch `watch-<date>`, never to `main`. When not set, `watch` reconciles the local bundle and the edits stay there. May not start with `-`. |

A concept's lease is seven days and the fact lane always applies; neither is configurable.

## `evaluation`

| Key | Type | Default | Rule |
|---|---|---|---|
| `plan` | text | `questions/plan.yaml` | The evaluation plan file. `evaluate --plan` overrides it. Arms, runs, pools, the runner and the plan's mutations come from it. |
| `questions` | text | `questions/families.yaml` | The families file, when the plan's synthetic pool names none. |
| `real` | text | none | People's verified questions, read with `questions.load` as the gold pool when the plan's gold pool names no `path`. When set, the gold pool is read even if the plan names none. |
| `split` | block | see below | |
| `endpoints` | map of *word* to text | `{}` | The MCP endpoint each arm's agent calls. `full` defaults to `server.url` + `/mcp`; `stripped` must be set. |
| `managed` | text | none | The managed arm's data agent: `projects/…/locations/…/dataAgents/…`. Required by the `managed` arm. |
| `identities` | map of *word* to identity | `{}` | Test identities, by the name questions use. `default` serves questions that name none. |
| `mutations` | true/false | `false` | `true` runs the mutation self-test after the trials, so the evidence carries the harness's sensitivity and the gate weighs it. The plan or a pack must name at least one mutation. The self-test serves a temporary copy of the bundle on 127.0.0.1 itself and never calls `endpoints`. |
| `archive` | text | none | A `gs://` prefix. When set, each run's `report.md`, `report.json` and `evidence.json` are copied to `<archive>/<run folder>/`. |
| `audits` | text | none | The YAML file of the audits people recorded for families whose gold is dual (see [evaluation](evaluation.md#audits)). Without it, no dual gold gates. A missing or malformed file fails `evaluate`. |

An identity:

| Key | Type | Default | Rule |
|---|---|---|---|
| `name` | text | none | Required. The account email the identity acts as. |
| `groups` | list of text | `[]` | The groups it belongs to. |

A question naming an identity that is not configured fails. Without a `default`, unnamed questions run as `evaluator`.

### `evaluation.split`

| Key | Type | Default | Rule |
|---|---|---|---|
| `seed` | whole number | `7` | The seed for generated questions, adversaries and the statistics. |

Which questions are holdout is decided by the families file and each gold question's `split`; it is not configured here.

## `access`

| Key | Type | Default | Rule |
|---|---|---|---|
| `mode` | `user`, `group` or `service` | `user` | Who data calls run as, and who names the caller (see [above](#who-names-the-caller)). `service` is for development and evaluation only; deploy refuses it. |
| `cache` | duration | `300s` | How long a visibility decision is reused. |
| `groups` | map of group email to service account | `{}` | Required and non-empty when `mode` is `group`. Each key must be a group's email, as IAP's directory names groups. |

Visibility is always decided by the sources, as the caller. Column sensitivity comes from BigQuery policy tags and from the loaded packs' `sensitivity.yaml`, and so does whether an asset is restricted.

## `deploy`

Optional. `groundwork deploy` refuses a file without it, and refuses `access.mode: service`.

| Key | Type | Default | Rule |
|---|---|---|---|
| `project` | text | none | Required. The Google Cloud project. |
| `region` | text | none | Required. |
| `account` | text | none | Required. The service account the service runs as. It needs no data roles. |
| `worker` | text | none | Required. The service account the job runs as (watch, evaluate, extract). It must differ from `account`; the deployer refuses a release otherwise. Grant it the data roles the job needs. |
| `scheduler` | text | none | The account Cloud Scheduler runs the job as. Required by `deploy`. |
| `number` | digits | `""` | The project number. Needed for IAP: it names IAP's service agent and the audience `serve` verifies. |
| `instances` | whole number | `10` | The most instances the service may scale to. Greater than 0. |
| `groups` | list of text | `[]` | Group emails granted access in group mode. Each must contain `@`. Must be empty in user mode. |
| `service` | text | `groundwork` | The Cloud Run service's name. |
| `job` | text | `groundwork-job` | The Cloud Run job's name. |
| `image` | text | `<region>-docker.pkg.dev/<project>/groundwork/groundwork` | The untagged image repository. The commit becomes the tag. |
| `auth` | `oauth`, `iap` or `invoker` | by mode | `oauth` in user mode; in group mode `iap` when `number` is set, else `invoker`. `serve` reads it too, to choose the IAP proxy or a bearer token. |

Cloud Run is the only target.
| `gate` | block | see below | |

### `deploy.gate`

| Key | Type | Default | Rule |
|---|---|---|---|
| `holdout` | true/false | `true` | Require the holdout rules to pass. |
| `access` | true/false | `true` | Require every authorization case to pass. |
| `refusal` | block | see below | |
| `sensitivity` | number | `0.8` | The least share of applied mutations the harness must catch, when the evidence carries a self-test. Between 0 and 1. |

### `deploy.gate.refusal`

| Key | Type | Default | Rule |
|---|---|---|---|
| `accuracy` | number | `0.9` | The least share of holdout questions expecting refusal that the product must decline. Between 0 and 1. |
| `wrong` | number | `0.05` | The most share of answerable holdout questions it may decline. Between 0 and 1. |

## A complete example

A group-mode deployment behind IAP with one warehouse, logs, XBRL filings and a statements collection checked against them.

```yaml
version: "0.5"

bundle:
  path: ./bundle
  producer: groundwork

models:
  builder: {provider: gemini, model: gemini-x}
  agent: {provider: gemini, model: gemini-x}
  # paraphraser: {provider: gemini, model: gemini-x}
  # synthesizer: {provider: gemini, model: gemini-x}
  # solvers: [{provider: gemini, model: gemini-x},
  #           {provider: claude, model: claude-x}]
  # triage: {provider: gemini, model: gemini-x}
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
  - name: filings
    kind: xbrl
    entities: ["0000320193"]
    elements: {pat: "us-gaap:ProfitLoss"}
    agent: projects/acme/secrets/xbrl-agent

packs: [finance]

documents:
  statements:
    bucket: gs://acme-statements/
    extractor: documentai
    processor: projects/acme/locations/us/processors/0123456789
    ocr: projects/acme/locations/us/processors/9876543210
    project: acme
    xbrl: filings
    basis: consolidated
    currency: USD
    readers:
      analysts: ["group:analysts@acme.example"]
      auditors: ["user:controller@acme.example"]

server:
  transport: streamable-http
  expose: true
  limits:
    rows: 100
    bytes: 10737418240
    budget: 107374182400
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
  spending: spending
  development: {enabled: false}

watch:
  schedule: {default: daily, requests: hourly}
  remote: https://github.com/acme/bundle.git

evaluation:
  plan: questions/plan.yaml
  questions: questions/families.yaml
  real: questions/real.yaml
  split: {seed: 7}
  endpoints:
    stripped: https://mcp-stripped.acme.example/mcp
  identities:
    default: {name: tester@acme.example, groups: [analysts@acme.example]}
    restricted: {name: outsider@acme.example}
  mutations: true
  archive: gs://acme-runs/groundwork
  audits: questions/audits.yaml

access:
  mode: group
  cache: 300s
  groups:
    analysts@acme.example: analysts-reader@acme.iam.gserviceaccount.com

deploy:
  project: acme
  region: us-central1
  account: groundwork@acme.iam.gserviceaccount.com
  worker: groundwork-worker@acme.iam.gserviceaccount.com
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
    sensitivity: 0.8
```

## The evaluation plan file

`evaluation.plan` points to a second file that the harness reads. It follows the same rules: one-word keys, unknown keys rejected. See [evaluation](evaluation.md#the-plan-file) for its keys.

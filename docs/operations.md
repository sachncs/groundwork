# Operations

This page walks through the commands in the order you use them, what each one writes, how a release runs on Cloud Run, and what to watch once it does.

## The commands in order

Every command takes `--config` (default `groundwork.yaml`). Exit codes: `0` on success, `1` when a check failed, `2` for a usage or configuration error. A Groundwork error prints as one line, never a traceback.

| # | Command | Does | Writes |
|---|---|---|---|
| 1 | `groundwork init` | Writes a starter `groundwork.yaml` with every block and its defaults. Refuses to overwrite an existing file. | `groundwork.yaml` |
| 2 | `groundwork preflight [--source S]` | Checks each source as the running identity: survey, read access, a refused write, and the expected number of writer calls. | Nothing |
| 3 | `groundwork build [--source S]` | Surveys, drafts a concept per asset, proves joins, drafts metrics from query history when enabled, publishes the packs' glossaries and metrics, and validates the bundle. | Draft concepts, pack concepts with their `.sql` files, `index.md` files and a `log.md` entry in the bundle |
| 4 | `groundwork verify C… --reviewer R` | Records a person's review of the named concepts. | A `human:<reviewer>` verification event on each |
| 5 | `groundwork serve` | Serves the bundle as an MCP server over streamable HTTP, on `PORT` (8080 locally). | Users' refresh tokens in the vault on sign-in; spent-code records; each caller's daily billed BigQuery bytes (`server.spending`, in user mode and in group mode) |
| 6 | `groundwork watch [S] [--asset A]` | Reconciles the bundle with one source or all, or with `--asset` only one asset. With `watch.remote`, reconciles a fresh clone, first reconciling each asset the server's drift lines name, and pushes a branch. | Fact-lane edits and renewed leases, a `log.md` entry, `.groundwork/state.json`; with `watch.remote`, a pushed `watch-<date>` branch holding them and `.groundwork/REVIEW.md`; prints review-lane proposals |
| 7 | `groundwork extract [collection]` | Reads each collection's PDFs from Cloud Storage and turns them into checked ledger facts. | Rows in BigQuery `ledger.documents` and `ledger.facts` |
| 8 | `groundwork evaluate [--plan P] [--split dev\|holdout]` | Runs the evaluation harness, then the mutation self-test when `evaluation.mutations` is on. | `runs/<UTC timestamp>/report.md`, `report.json` and `evidence.json`; copies of them under `evaluation.archive` when set |
| 9 | `groundwork evolve --run <folder>` | Classifies a run's development failures and proposes the kind of edit that would fix each. | Prints a Markdown summary; never edits the bundle |
| 10 | `groundwork deploy <run> [--previous P] [--dry\|--apply]` | Runs the gate on a run's evidence, then prints the release commands, or runs them with `--apply`. | With `--apply`: an image, a Cloud Run service and job, grants and Scheduler triggers |
| 11 | `groundwork bridge <corpus> [--arm A] [--history H] [--database D] [--budget N] [--schema full\|found] [--decoys K --scale N] [--haystack] [--replay]` | Scores, with no model, whether definitions help retrieval find the columns a corpus's held-out questions read ([evaluation](evaluation.md#the-bridge-evaluation)). Needs no configuration. | `runs/bridge-<UTC timestamp>/bridge.json` and `bridge.md`, or under `--out`; the bundles and database copies it built under `work/` |
| 12 | `groundwork solve <corpus> [--arm A] [--history H] [--database D] [--renamed] [--limit N] [--budget N] [--schema full\|found] [--decoys K --scale N]` | Has `models.agent` write one SQLite query per held-out question through each arm, runs it read-only and rules on its rows ([evaluation](evaluation.md#execution-accuracy)). Needs only a `models` block. | `runs/solve-<UTC timestamp>/solve.json` and `solve.md`, or under `--out`; bundles and renamed copies under `work/`; every model reply under `--cache` (`.groundwork/cache/replies`) |
| 13 | `groundwork smoke <corpus> --database D [--limit N] [--history none\|full] [--timeout S]` | Builds one database into a bundle, serves it with the real MCP server on 127.0.0.1, and has the subject agent on `models.agent` answer its first N sound held-out questions through it ([evaluation](evaluation.md#product-smoke)). Exit code 1 when no question led to a tool call. | `runs/smoke-<UTC timestamp>/smoke.json`, or under `--out`; the bundle under `work/` |

### Notes on each

**preflight.** Runs as the running identity's application default credentials, narrowed to the read-only scopes: the build service account in production, a developer locally. For each source it surveys, asks whether the identity may read the first asset, and tries a harmless `DELETE … WHERE FALSE` that must be refused. It prints the asset count and an estimate of writer calls, the main cost of a build. The refused write is caught by Groundwork's own statement checks before it reaches the platform, so it does not by itself prove the platform would refuse a write.

**build.** Human work is never overwritten. A concept whose current verification is a person's is kept as it is, and what the build would have written is recorded as a proposed diff. A rebuild that changes nothing keeps the original generated event. Every failure and validation problem is printed; any of them makes the exit code 1. Query history is read only for BigQuery sources with `history.enabled: true`. The packs in `packs:` are loaded from `packs/` and handed to the drafter: their glossary and metric concepts are published as written, with each metric's `.sql` and `.attest.sql`, and their `sensitivity.yaml` column patterns mark matching columns sensitive, and their `restricted` globs mark matching assets restricted, in drafts and join proofs. The writer is wrapped so the packs' `patterns` are redacted from every prompt, and every drafted concept is redacted the same way before it is written.

**verify.** The reviewer must look like a person's identifier, not a service account or a bot, and one call verifies at most 20 concepts, so bulk rubber-stamping stays visible. Every concept is read before any is written, so one bad path leaves the bundle unchanged. A concept stays human-reviewed until its content changes.

**serve.** Needs `server.url` and `server.secret`. In user mode it also needs `server.google` and `server.vault.key`. `access.mode` chooses who names each request's caller ([configuration](configuration.md#who-names-the-caller)):

- **user**: the server's own OAuth tokens, with the OAuth endpoints served.
- **group behind IAP** (`deploy.auth: iap`, or `deploy.number` set): IAP's signed assertion, verified for the audience `/projects/<number>/locations/<region>/services/<service>`, with the caller's groups looked up in Cloud Identity. No OAuth endpoints are served, and a guard answers 401 to any request without a valid assertion.
- **group behind run.invoker**: the server's own tokens. The server does not exchange Google sign-ins outside user mode, so only clients handed a token (such as the evaluation harness) can call it.
- **service**: `server.development.principal` for every request, and only with `server.development.enabled: true`; otherwise every request is refused.

**watch.** A reconcile surveys each source, fingerprints what it holds, re-checks the claims that are due, sketches again the columns of tables whose concepts record sketches and are due (see `sketch` in [configuration](configuration.md#sources)), classifies each change, finds every concept, metric and evaluation question that depends on it, and routes it:

| Lane | Gets | Effect |
|---|---|---|
| Fact | Added or retyped columns, a removed asset, a broken claim, on concepts no person has reviewed | Written to the bundle at once. A removed asset's concept is deprecated; a broken claim marks its concept stale. |
| Review | Anything touching a human-reviewed concept, deletions, renames, joins, metrics, re-drafted text, redefined columns, broken claims | Printed as a proposal for a person. |

A column is redefined when it keeps its name but its values move. With the table's row count unchanged, any change to the values counts, since they were rewritten in place. Once rows were added or removed, only a move growth would not make counts: a recorded code gone, a code's or the nulls' share of rows moving by more than a tenth, or the range of numbers growing or shrinking tenfold. Its impact is every statement whose lineage reads the column.

`--asset A` reconciles only the asset `A` (a fully qualified name, such as `acme.sales.orders`): every source is surveyed, so a rename is still recognized, but only changes to that asset are routed. It cannot be combined with a source name, and it reads no drift lines. The state file records it under `triggered`, not as a full reconcile.

Each confirmed concept's lease (`stale_after`) is renewed only when less than two days remain, so most reconciles rewrite nothing. If watching stops, leases run out and concepts report stale, which makes the failure visible to every agent.

Where the edits go depends on `watch.remote`:

- **Without it**, the local bundle is reconciled and the command says the edits stay there. Commit them yourself.
- **With it**, as in the job, the command clones the remote into a temporary folder (`git clone --quiet -- <remote> <folder>`), reads the server's drift lines when a `deploy` block is set (see [drift signals](#drift-signals)), reconciles each drifted asset and then the clone, and publishes: it checks out `watch-<YYYY-MM-DD>`, writes the review lane's proposals into `.groundwork/REVIEW.md`, commits as "Groundwork watch", and pushes that one branch to the remote. It never pushes to `main` or `master`. It prints the branch and commit; a person or CI opens the pull request from it. A reconcile that wrote and proposed nothing pushes no branch. One branch is made per day, so a second push on the same day fails at the push. Every Git command runs as a list of arguments, never through a shell.

**extract.** Runs from the configuration alone. For each collection (or the one named) it lists the PDFs under `documents.<name>.bucket` and downloads each once, as the running identity: the worker account in the job, application default credentials locally. The entity is the folder the PDF lies in; the basis and currency come from the collection. `pypdf` reads each page's text layer; pages with none go to the Document AI OCR processor `documents.<name>.ocr` names, and without one the run stops. The pack's document kind then chooses the locator, normalizer and checks, and `documents.<name>.extractor` the extractor (`gemini` reads the same page text). When `documents.<name>.xbrl` names an XBRL source, each figure is compared with the filing (V7). Before any document is read, the ledger's tables and view are created if missing and each pack's row access policies are applied, granted to `documents.<name>.readers`. After the facts load, the pack's `checks.sql` runs against the ledger, and any fact an assertion names is held with the assertion's message. A document is read once per extractor; facts for a document are replaced as a unit, so a crash is repaired by the next run without duplicates; facts that fail a check are stored with status `review` and their reasons; and the exit code is 1 when any fact was held.

**evaluate.** Reads the plan and the packs. The synthetic pool comes from the families file; the gold pool from people's verified questions (`questions.load`) at the plan's `pools.gold.path` or `evaluation.real`; the adversarial pool from the plan's adversaries and then each pack's (`suites.select`) over the bundle's concepts. The harness gets the judges the packs' suites and the questions name, plus grounding. The report's audits are computed for every family whose gold is dual: whether its metamorphic relations hold on the gold, and whether `evaluation.audits` records a passed audit. With `evaluation.mutations: true`, the mutation self-test (`sensitivity.measure`) then runs the plan's and the packs' mutations against a server of its own: the bundle is copied to a temporary folder and served on 127.0.0.1, in a background thread, with the configured sources and credentials; each mutation is written into the copy, the touched holdout questions are asked again of the full arm's agent pointed at that server, and the original concepts are written back. The configured bundle and the deployed endpoint are never touched, and the servers stop at the end. `evidence.json` holds every verdict, the families' audits and the self-test, with the bundle commit (from `GROUNDWORK_COMMIT`, else `git rev-parse HEAD` in the bundle folder) and the configuration hash (the first 40 hex digits of the SHA-256 of the configuration). The gate reads this file. The gate's holdout rules read every question that counts by its oracle, whatever its pool (see [evaluation](evaluation.md#how-the-gate-reads-a-report)). With `evaluation.archive`, the three files are copied to `<archive>/<run folder>/` and each URI is printed.

**evolve.** Each failed development trial falls into exactly one class: `coverage`, `agent`, `retrieval`, `ranking`, `join` or `metric`. No generated question records the tables its gold reads, so the classes that need them are not reached today. Before any proposed edit enters the bundle, a lint flags concept text that copies a development question's wording, so the bundle never learns the test. With `models.triage` set, a model also explains each failure in a Triage section, for people only: a note is flagged `disagree` when its class differs from the deterministic one, which stays the class reported, and `invalid` when it cites a call the answer never made.

**deploy.** Without `--apply`, the commands are printed, not run. With `--previous`, the gate compares against the deployed release's evidence; without it, the run is judged as a first deploy. The command exits 1 when the gate refuses.

## Drift signals

A drift signal is the server telling the watch job that a source no longer holds what the bundle describes. It is a hint, never a change: the watcher surveys and decides, and reconcile stays the source of truth.

1. **The server sees it.** A data call (`query` or `metric`) finds a table or object gone, and the source raises `Drift`. The caller gets a tool error saying the source no longer matches the bundle and that the concept may be stale until the watcher reconciles it. The concept is named when the tools can tell which one it is and the caller may see it: for a metric, the metric itself; for a query, the concept bound to the asset that the platform's message, or else the statement, names. A hidden concept is never named; the hint then says only "a concept".
2. **The server logs it.** The same call writes exactly one JSON line to stdout, at warning level, through an injected logger (by default Python's `logging`):

   ```json
   {"event": "drift", "source": "warehouse", "asset": "acme.sales.orders", "concept": "bigquery/acme/sales/orders", "at": "2026-12-01T09:30:00+00:00"}
   ```

   `asset` and `concept` are `null` when the tools cannot tell them, for example when a statement names several tables and the platform's message names none. The line never holds the caller's identity, the statement or the platform's message. Cloud Run ships it to Cloud Logging as a `jsonPayload` in the service's `run.googleapis.com/stdout` log. No other line is logged per call.
3. **The watch job reads it.** With `watch.remote` and a `deploy` block, `groundwork watch` first reads drift lines through a Logs source over `run.googleapis.com/stdout` in `deploy.project`, with the filter `resource.type="cloud_run_revision" AND resource.labels.service_name="<deploy.service>" AND jsonPayload.event="drift"`. The window starts at the earliest full reconcile recorded in `.groundwork/state.json`, but never more than `server.limits.window` (24 hours by default) before now, and at most `server.limits.entries` lines are read. No new key configures this.
4. **The watch job triggers.** An event no newer than its source's last full reconcile, or its asset's last trigger, in the state file is ignored. Each remaining asset is reconciled once (`drift: reconciling <asset>` is printed), however many lines name it, oldest first. A line without an asset triggers nothing. Then the scheduled full reconcile runs, and the publish step pushes the edits and proposals of all of them on one branch, as before.

The job reads the logs as `deploy.worker`, so grant it `roles/logging.viewer` on `deploy.project`; the release plan does not grant it. If the worker cannot read the logs, the job prints `drift: lines not read: <reason>` and runs the scheduled reconcile all the same. Without a `deploy` block, or without `watch.remote`, no drift lines are read.

**Push-based change events are not implemented.** Nothing subscribes to audit-log triggers, Cloud Storage notifications or catalog change feeds, and no event starts a reconcile on its own. Watch is schedule-driven (Cloud Scheduler) and drift-driven (the server's lines, read when the scheduled job runs), so a change no caller trips over is found at the next scheduled reconcile, and a drift line waits for it too. `--asset` exists so that an operator, or a future event handler, can reconcile one asset by hand; reconcile stays the source of truth either way.

## One image, several modes

The `Dockerfile` builds one image for every use.

- It installs the locked dependencies with `uv`, without development tools.
- It copies the bundle folder in at the commit the gate admitted (`BUNDLE` and `COMMIT` build arguments) and records the commit as `GROUNDWORK_COMMIT` and as the image's revision label.
- It installs Git, so a watch job can clone the bundle repository and push its branch.
- It runs as a non-root user (`groundwork`, uid 10001) that owns the working directory, `runs/` and the bundle copy.
- Its entry point is `groundwork`; its default argument is `serve`.

| Runs as | Arguments | Purpose |
|---|---|---|
| Cloud Run service | `serve` (the default) | The MCP server. |
| Cloud Run job | `watch` (the job's default) | Scheduled reconcile of every source. |
| Cloud Run job | `watch <source>` | Reconcile one source on its own schedule. |
| Cloud Run job | `evaluate` | Run the evaluation, sharded across tasks. |
| Cloud Run job | `extract` | Read documents into the ledger. |

Run a mode once with `gcloud run jobs execute <job> --args=<mode> --wait`. The release plan gives this exact command.

The job runs as `deploy.worker`, never as the server's account. Know what the job modes do, and what has not been tried against a live project:

- **watch** with `watch.remote` set clones the bundle repository into a temporary folder, reconciles it and pushes a `watch-<date>` branch, so nothing is lost when the task ends. Without `watch.remote` the edits land in the image's own copy of the bundle and are lost with the task. The worker needs credentials Git can push with (for example a credential helper or a token in the remote URL's environment); that setup is not part of the release plan and has not been verified against a live repository.
- **evaluate** writes `runs/<timestamp>/` inside the container and, with `evaluation.archive`, copies it to Cloud Storage as the worker. Each task of a sharded run writes and archives only its own shard's report, in its own folder.
- **extract** reads documents from Cloud Storage as the worker, creates the ledger if need be, applies the packs' row access policies and loads the ledger; the worker needs read access to the bucket, the OCR processor, BigQuery write access to the `ledger` dataset, and `bigquery.rowAccessPolicies.create` with `bigquery.tables.setIamPolicy` on its tables.

## Schedules

Cloud Scheduler triggers the job's watch mode. Each key of `watch.schedule` becomes one Scheduler job, named `<job>-watch-<source>`, that calls the Cloud Run Admin API to run the job with its arguments overridden: `watch` for `default`, `watch <source>` for a named source.

| Schedule | Cron (UTC) |
|---|---|
| `hourly` | `0 * * * *` |
| `daily` | `0 0 * * *` |
| `weekly` | `0 0 * * 1` |
| a five-field cron line | as written |

The Scheduler runs as its own service account, which is granted `roles/run.jobsExecutorWithOverrides` on the job and nothing else. `run.invoker` is not enough: it may run the job but not override its arguments, which every trigger does. Each trigger sends an OAuth token for that account, since the Cloud Run Admin API is a Google API and takes OAuth, not OIDC. The first release creates the triggers; later releases update them.

## The gate before deploy

`deploy` ships nothing the gate did not admit. The gate reads `evidence.json` from the run folder: every verdict, with the bundle commit and configuration hash the run used. It blocks on any failed rule:

- the report names no commit or configuration hash;
- more than 5% of trials gave no output;
- first deploy: the full arm does not credibly beat the stripped arm on holdout;
- later deploy: the candidate credibly regressed against the deployed release, or a question tagged `critical` flipped to wrong;
- abstention on holdout is outside `deploy.gate.refusal`;
- any access case of the product failed, in any run;
- the evidence carries a mutation self-test and the harness caught less than `deploy.gate.sensitivity` (80%) of the mutations that applied.

Every blocking reason is listed. The rules are explained in [evaluation](evaluation.md#how-the-gate-reads-a-report).

The deployer then refuses a release whose commit or configuration hash differs from what the gate judged. The hash is recomputed from `groundwork.yaml` at deploy time, so editing the file after the evaluation blocks the deploy until you evaluate again. `access.mode: service` is refused outright, and so is a deploy block without `scheduler`, without `worker`, or whose `worker` is `account`.

## What a release runs

A release is a fixed list of commands. The plan lists them; the deployer runs them in order and stops at the first that fails, naming the step.

| Step | Command |
|---|---|
| `build` | `docker build` for `linux/amd64` with the bundle and commit, tagged `<image>:<commit>` |
| `push` | `docker push` |
| `service` | `gcloud run deploy` with the image, the service account, `--max-instances` (10 by default), labels `commit=…,config=…`, and the ingress flags below |
| `job` | `gcloud run jobs deploy` with the same image, `--service-account=<deploy.worker>`, default arguments `watch` |
| `grant …` | IAM bindings: the IAP service agent (IAP only), each group, and the Scheduler account on the job |
| `trigger …` | One Cloud Scheduler HTTP job per schedule |

Ingress follows the access mode:

| Mode | Auth | Ingress | Who is granted |
|---|---|---|---|
| `user` | `oauth` | `--allow-unauthenticated`; the app validates its own tokens | Nobody; only the Scheduler on the job |
| `group` | `iap` | `--no-allow-unauthenticated --iap` | The IAP service agent may invoke; each group may pass IAP |
| `group` | `invoker` | `--no-allow-unauthenticated` | Each group gets `run.invoker` |

## Verified commands

Every command the release plan produces was checked, flag by flag, against the official gcloud reference on 2026-12-01. All are on the GA track; none needs `alpha` or `beta`. Placeholders are in angle brackets.

```sh
docker build --platform=linux/amd64 --build-arg=BUNDLE=<bundle> \
  --build-arg=COMMIT=<commit> --tag=<image>:<commit> .
docker push <image>:<commit>

gcloud run deploy <service> --project=<project> --region=<region> \
  --image=<image>:<commit> --service-account=<account> \
  --max-instances=<n> --labels=commit=<commit>,config=<hash> \
  --ingress=all --allow-unauthenticated --quiet
# group mode: --no-allow-unauthenticated, plus --iap behind IAP

gcloud run jobs deploy <job> --project=<project> --region=<region> \
  --image=<image>:<commit> --service-account=<worker> \
  --labels=commit=<commit>,config=<hash> --args=watch --quiet

gcloud run services add-iam-policy-binding <service> \
  --project=<project> --region=<region> \
  --member=serviceAccount:service-<number>@gcp-sa-iap.iam.gserviceaccount.com \
  --role=roles/run.invoker --quiet
gcloud iap web add-iam-policy-binding --project=<project> \
  --region=<region> --resource-type=cloud-run --service=<service> \
  --member=group:<group> --role=roles/iap.httpsResourceAccessor --quiet
gcloud run services add-iam-policy-binding <service> \
  --project=<project> --region=<region> \
  --member=group:<group> --role=roles/run.invoker --quiet
gcloud run jobs add-iam-policy-binding <job> \
  --project=<project> --region=<region> \
  --member=serviceAccount:<scheduler> \
  --role=roles/run.jobsExecutorWithOverrides --quiet

gcloud scheduler jobs create http <job>-watch-<source> \
  --project=<project> --location=<region> --schedule='<cron>' \
  --time-zone=Etc/UTC \
  --uri=https://run.googleapis.com/v2/projects/<project>/locations/<region>/jobs/<job>:run \
  --http-method=POST --headers=Content-Type=application/json \
  --message-body='{"overrides":{"containerOverrides":[{"args":["watch"]}]}}' \
  --oauth-service-account-email=<scheduler> --quiet
# later releases: jobs update http, with --update-headers

gcloud run jobs execute <job> --project=<project> --region=<region> \
  --args=<mode> --wait
gcloud run services update-traffic <service> --project=<project> \
  --region=<region> --to-revisions=<service>-<revision>=100 --quiet
```

Behind IAP, `--iap` on deploy does not grant the IAP service agent `run.invoker` when run from gcloud, so the plan grants it. Running `gcloud run jobs execute` with `--args` overrides the job's arguments, so whoever runs it needs `run.jobs.runWithOverrides` on the job, for example through `roles/run.developer`; `run.invoker` alone is refused.

The release plan does not grant the server's account Firestore access. It needs `roles/datastore.user` on `deploy.project`: in user mode for the vault, the spent codes and `server.spending`, and in group mode for `server.spending`, the daily byte counts. A server that cannot write the count refuses every BigQuery call. Give each of those collections a TTL policy on its `expiry` field.

## Rollback

Rollback is by revision. Every revision carries the labels of its commit and configuration hash, which say what a rollback restores. The deployer can produce the rollback command but never runs it, so a person confirms it; no CLI command exposes it yet, so run it yourself:

```sh
gcloud run services update-traffic <service> \
  --project=<project> --region=<region> \
  --to-revisions=<service>-<revision>=100 --quiet
```

This moves all service traffic. The job keeps its image until the next release.

## What to watch

Groundwork writes one structured log line of its own: the server's drift line (see [drift signals](#drift-signals)). Everything else you see is each command's printed output (one line per error, on stderr), which Cloud Run captures for the service and each job execution, plus Cloud Run's request logs and the Cloud Scheduler job history.

| Signal | Where | Means |
|---|---|---|
| `deploy stopped at step …` | Deploy output | A release command failed; the message names the step and the exact command. Later steps did not run. |
| `the gate refused commit …` | Deploy output | Every blocking reason is listed beneath it. |
| Stale concepts | `about` counts; the `stale` flag on every search hit | Leases ran out: the watch job is not running, or failing. Check its executions. |
| `review: …` lines | Watch output | Changes a person must review. Unreviewed proposals mean the bundle lags its sources. |
| `jsonPayload.event="drift"` lines | Cloud Logging, the service's stdout log | A caller found a source changed under the bundle. The next scheduled watch reconciles each named asset first. A steady stream for one asset means its reconcile proposes a change no one has merged. |
| `drift: reconciling <asset>` | Watch job output | A drift line triggered a reconcile of that asset before the full one. |
| `pushed branch watch-<date> at <commit>` | Watch job output | A reconcile's edits wait on that branch, with `.groundwork/REVIEW.md` listing the proposals. Open and merge a pull request; unmerged branches mean the served bundle lags. |
| `the harness caught N of M mutations` | Evaluate output | The self-test's sensitivity. Below `deploy.gate.sensitivity`, the gate refuses the run. |
| `archived gs://…` lines | Evaluate job output | Where the run's evidence was kept. Missing lines mean `evaluation.archive` is unset and the run died with its container. |
| Dated entries | `log.md` in the bundle | One entry per build and reconcile. A missing day means a missed run. |
| `Breach` and `Denial` tool errors | MCP tool results | A query hit a cap or tried to write, or the platform refused a caller. |
| 401 responses | Cloud Run request logs | Requests without a valid server token. A burst on a user-mode service is someone probing the public endpoint. |
| Facts held for review | `ledger.facts` rows with status `review`; `unlocated` and `empty` rows in `ledger.documents` | Extraction needs a person. |
| Withheld headline | `report.md` | More than 5% of trials gave no output; fix the run before reading any number. |

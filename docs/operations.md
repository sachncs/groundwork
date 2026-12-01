# Operations

This page walks through the commands in the order you use them, what each one writes, how a release runs on Cloud Run, and what to watch once it does.

## The commands in order

Every command takes `--config` (default `groundwork.yaml`). Exit codes: `0` on success, `1` when a check failed, `2` for a usage or configuration error. A Groundwork error prints as one line, never a traceback.

| # | Command | Does | Writes |
|---|---|---|---|
| 1 | `groundwork init` | Writes a starter `groundwork.yaml` with every block and its defaults. Refuses to overwrite an existing file. | `groundwork.yaml` |
| 2 | `groundwork preflight [--source S]` | Checks each source as the running identity: survey, read access, a refused write, and the expected number of writer calls. | Nothing |
| 3 | `groundwork build [--source S]` | Surveys, drafts a concept per asset, proves joins, drafts metrics from query history when enabled, publishes and validates the bundle. | Draft concepts, `index.md` files and a `log.md` entry in the bundle |
| 4 | `groundwork verify C… --reviewer R` | Records a person's review of the named concepts. | A `human:<reviewer>` verification event on each |
| 5 | `groundwork serve` | Serves the bundle as an MCP server over streamable HTTP, on `PORT` (8080 locally). | Users' refresh tokens in the vault on sign-in; spent-code records |
| 6 | `groundwork watch [S]` | Reconciles the bundle with one source or all. | Fact-lane edits and renewed leases in the bundle, a `log.md` entry, `.groundwork/state.json`; prints review-lane proposals |
| 7 | `groundwork extract [collection]` | Turns statement documents into checked ledger facts. | Rows in BigQuery `ledger.documents` and `ledger.facts` |
| 8 | `groundwork evaluate [--plan P] [--split dev\|holdout]` | Runs the evaluation harness. | `runs/<UTC timestamp>/report.md`, `report.json` and `evidence.json` |
| 9 | `groundwork evolve --run <folder>` | Classifies a run's development failures and proposes the kind of edit that would fix each. | Prints a Markdown summary; never edits the bundle |
| 10 | `groundwork deploy <run> [--previous P] [--dry\|--apply]` | Runs the gate on a run's evidence, then prints the release commands, or runs them with `--apply`. | With `--apply`: an image, a Cloud Run service and job, grants and Scheduler triggers |

### Notes on each

**preflight.** Runs as the running identity's application default credentials, narrowed to the read-only scopes: the build service account in production, a developer locally. For each source it surveys, asks whether the identity may read the first asset, and tries a harmless `DELETE … WHERE FALSE` that must be refused. It prints the asset count and an estimate of writer calls, the main cost of a build. The refused write is caught by Groundwork's own statement checks before it reaches the platform, so it does not by itself prove the platform would refuse a write.

**build.** Human work is never overwritten. A concept whose current verification is a person's is kept as it is, and what the build would have written is recorded as a proposed diff. A rebuild that changes nothing keeps the original generated event. Every failure and validation problem is printed; any of them makes the exit code 1. Query history is read only for BigQuery sources with `history.enabled: true`.

**verify.** The reviewer must look like a person's identifier, not a service account or a bot, and one call verifies at most 20 concepts, so bulk rubber-stamping stays visible. Every concept is read before any is written, so one bad path leaves the bundle unchanged. A concept stays human-reviewed until its content changes.

**serve.** Needs `server.url` and `server.secret`. In user mode it also needs `server.google` and `server.vault.key`. In group and service mode the server only issues and validates its own tokens: it does not exchange Google sign-ins, so the `/callback` step answers that sign-in is not configured.

**watch.** A reconcile surveys each source, fingerprints what it holds, re-checks the claims that are due, classifies each change, finds every concept, metric and evaluation question that depends on it, and routes it:

| Lane | Gets | Effect |
|---|---|---|
| Fact | Added or retyped columns, a removed asset, a broken claim, on concepts no person has reviewed | Written to the bundle at once. A removed asset's concept is deprecated; a broken claim marks its concept stale. |
| Review | Anything touching a human-reviewed concept, deletions, renames, joins, metrics, re-drafted text, broken claims | Printed as a proposal for a person. |

Each confirmed concept's lease (`stale_after`) is renewed only when less than two days remain, so most reconciles rewrite nothing. If watching stops, leases run out and concepts report stale, which makes the failure visible to every agent.

**extract.** The pipeline is built (`documents.<name>` and the pack's document kind choose the locator, extractor, normalizer and checks), but the command cannot run end to end yet: nothing reads a document's page text, so `extract` stops with "extract needs a reader of document page text; none is wired". When it runs, a document is read once per extractor; facts for a document are replaced as a unit, so a crash is repaired by the next run without duplicates; facts that fail a check are stored with status `review` and their reasons; and the exit code is 1 when any fact was held.

**evaluate.** Reads the plan, generates the synthetic pool from the families file and the adversarial pool from the bundle's concepts, builds the arms, and runs the harness. The gold pool has a reader (`questions.load`) that `evaluate` does not call yet; it is left out with a note. `evidence.json` holds every verdict with the bundle commit (from `GROUNDWORK_COMMIT`, else `git rev-parse HEAD` in the bundle folder) and the configuration hash (the first 40 hex digits of the SHA-256 of the configuration). The gate reads this file. The gate's holdout rules read every question that counts by its oracle, whatever its pool (see [evaluation](evaluation.md#how-the-gate-reads-a-report)). The plan's `mutations` and `gates` keys are read but not acted on.

**evolve.** Each failed development trial falls into exactly one class: `coverage`, `agent`, `retrieval`, `ranking`, `join` or `metric`. No generated question records the tables its gold reads, so the classes that need them are not reached today. Before any proposed edit enters the bundle, a lint flags concept text that copies a development question's wording, so the bundle never learns the test.

**deploy.** Without `--apply`, the commands are printed, not run. With `--previous`, the gate compares against the deployed release's evidence; without it, the run is judged as a first deploy. The command exits 1 when the gate refuses.

## One image, several modes

The `Dockerfile` builds one image for every use.

- It installs the locked dependencies with `uv`, without development tools.
- It copies the bundle folder in at the commit the gate admitted (`BUNDLE` and `COMMIT` build arguments) and records the commit as `GROUNDWORK_COMMIT` and as the image's revision label.
- It runs as a non-root user (`groundwork`, uid 10001).
- Its entry point is `groundwork`; its default argument is `serve`.

| Runs as | Arguments | Purpose |
|---|---|---|
| Cloud Run service | `serve` (the default) | The MCP server. |
| Cloud Run job | `watch` (the job's default) | Scheduled reconcile of every source. |
| Cloud Run job | `watch <source>` | Reconcile one source on its own schedule. |
| Cloud Run job | `evaluate` | Run the evaluation, sharded across tasks. |
| Cloud Run job | `extract` | Read documents into the ledger. |

Run a mode once with `gcloud run jobs execute <job> --args=<mode> --wait`. The release plan gives this exact command.

Know what the job modes can and cannot do as the code stands:

- **watch** writes to the bundle copy baked into the image. Nothing pushes those edits back to Git, so they are lost when the task ends. The image also copies the bundle as root and runs as uid 10001, so the copy is not writable by the running user. Treat scheduled watch as unproven until the bundle has a writable home that is committed back.
- **evaluate** writes `runs/<timestamp>/` inside the container, which is also lost when the task ends, and each task of a sharded run writes only its own shard's report.
- **extract** cannot run yet: no reader of page text is wired (see above).

## Schedules

Cloud Scheduler triggers the job's watch mode. Each key of `watch.schedule` becomes one Scheduler job, named `<job>-watch-<source>`, that calls the Cloud Run Admin API to run the job with its arguments overridden: `watch` for `default`, `watch <source>` for a named source.

| Schedule | Cron (UTC) |
|---|---|
| `hourly` | `0 * * * *` |
| `daily` | `0 0 * * *` |
| `weekly` | `0 0 * * 1` |
| a five-field cron line | as written |

The Scheduler runs as its own service account, which is granted `run.invoker` on the job and nothing else. The first release creates the triggers; later releases update them.

## The gate before deploy

`deploy` ships nothing the gate did not admit. The gate reads `evidence.json` from the run folder: every verdict, with the bundle commit and configuration hash the run used. It blocks on any failed rule:

- the report names no commit or configuration hash;
- more than 5% of trials gave no output;
- first deploy: the full arm does not credibly beat the stripped arm on holdout;
- later deploy: the candidate credibly regressed against the deployed release, or a question tagged `critical` flipped to wrong;
- abstention on holdout is outside `deploy.gate.refusal`;
- any access case failed, in any run of any arm.

Every blocking reason is listed. The rules are explained in [evaluation](evaluation.md#how-the-gate-reads-a-report).

The deployer then refuses a release whose commit or configuration hash differs from what the gate judged. The hash is recomputed from `groundwork.yaml` at deploy time, so editing the file after the evaluation blocks the deploy until you evaluate again. `access.mode: service` is refused outright, and so is a deploy block without `scheduler`.

## What a release runs

A release is a fixed list of commands. The plan lists them; the deployer runs them in order and stops at the first that fails, naming the step.

| Step | Command |
|---|---|
| `build` | `docker build` with the bundle and commit, tagged `<image>:<commit>` |
| `push` | `docker push` |
| `service` | `gcloud run deploy` with the image, the service account, `--max-instances` (10 by default), labels `commit=…,config=…`, and the ingress flags below |
| `job` | `gcloud run jobs deploy` with the same image and account, default arguments `watch` |
| `grant …` | IAM bindings: the IAP service agent (IAP only), each group, and the Scheduler account on the job |
| `trigger …` | One Cloud Scheduler HTTP job per schedule |

Ingress follows the access mode:

| Mode | Auth | Ingress | Who is granted |
|---|---|---|---|
| `user` | `oauth` | `--allow-unauthenticated`; the app validates its own tokens | Nobody; only the Scheduler on the job |
| `group` | `iap` | `--no-allow-unauthenticated --iap` | The IAP service agent may invoke; each group may pass IAP |
| `group` | `invoker` | `--no-allow-unauthenticated` | Each group gets `run.invoker` |

The exact flags of the `add-iam-policy-binding` commands have not been checked against a live gcloud release; check them against the version you use before the first deploy.

## Rollback

Rollback is by revision. Every revision carries the labels of its commit and configuration hash, which say what a rollback restores. The deployer can produce the rollback command but never runs it, so a person confirms it; no CLI command exposes it yet, so run it yourself:

```sh
gcloud run services update-traffic <service> \
  --project=<project> --region=<region> \
  --to-revisions=<service>-<revision>=100 --quiet
```

This moves all service traffic. The job keeps its image until the next release.

## What to watch

Groundwork writes no structured logs of its own. What you see is each command's printed output (one line per error, on stderr), which Cloud Run captures for the service and each job execution, plus Cloud Run's request logs and the Cloud Scheduler job history.

| Signal | Where | Means |
|---|---|---|
| `deploy stopped at step …` | Deploy output | A release command failed; the message names the step and the exact command. Later steps did not run. |
| `the gate refused commit …` | Deploy output | Every blocking reason is listed beneath it. |
| Stale concepts | `about` counts; the `stale` flag on every search hit | Leases ran out: the watch job is not running, or failing. Check its executions. |
| `review: …` lines | Watch output | Changes a person must review. Unreviewed proposals mean the bundle lags its sources. |
| Dated entries | `log.md` in the bundle | One entry per build and reconcile. A missing day means a missed run. |
| `Breach` and `Denial` tool errors | MCP tool results | A query hit a cap or tried to write, or the platform refused a caller. |
| 401 responses | Cloud Run request logs | Requests without a valid server token. A burst on a user-mode service is someone probing the public endpoint. |
| Facts held for review | `ledger.facts` rows with status `review`; `unlocated` and `empty` rows in `ledger.documents` | Extraction needs a person. |
| Withheld headline | `report.md` | More than 5% of trials gave no output; fix the run before reading any number. |

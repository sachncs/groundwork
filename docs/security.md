# Security

Groundwork's rule is simple: the data platform decides who sees what. Groundwork never widens access, and it narrows it wherever it can. This page describes the access model, how each request's caller is named, the OAuth facade, the guardrails on every data call, what never enters a prompt or the bundle, and the residual risks we know of.

## The access model

### Read-only scopes

Every credential Groundwork issues carries exactly these Google scopes, and no others:

| Scope | Allows |
|---|---|
| `bigquery.readonly` | BigQuery reads |
| `logging.read` | Cloud Logging reads |
| `devstorage.read_only` | Cloud Storage reads |

The scopes are fixed in `groundwork/credentials/scopes.py`. Whatever roles an identity holds, a call made with these scopes cannot write. For BigQuery, every job goes through `jobs.query`, the method the read-only scope admits, so Google refuses any write and Groundwork reports the refusal as a `Breach`. A first-keyword check (`SELECT` or `WITH` only) runs before the call; it gives a clearer error sooner but is not what stops writes.

### Caller credentials in three modes

Every data call runs as the caller. `access.mode` chooses how.

| Mode | Data calls run as | Use |
|---|---|---|
| `user` | The caller, with their own Google grant. The server keeps each user's refresh token in the vault and builds fresh credentials from it on every call, through its own OAuth client and the read-only scopes. | Production. Row-level security and column policies apply to the person. |
| `group` | A service account mapped to the caller's group in `access.groups`. The server impersonates it for five minutes at a time, narrowed to the read-only scopes. The first of the caller's groups with a mapping wins. | Production, when roles are granted per group. |
| `service` | The server's own application default credentials, narrowed to the read-only scopes, for every caller alike. | Development and evaluation only. `deploy` refuses it. |

Credentials are issued per request and never handed from one principal to another. This is the `Credentials` seam's contract, and its conformance suite checks it.

### The server holds no data roles

In `user` and `group` mode, answering a caller needs no BigQuery, Logging or Storage read roles on the server's own account. Every data call and every visibility check runs with the caller's credentials. The server needs only what lets it act for callers: permission to impersonate the group accounts and to write the `server.spending` Firestore collection in group mode, and access to the vault (the Firestore collections and the Cloud KMS key) in user mode. In `service` mode the server's account must hold data roles itself, which is one reason that mode is never deployed.

Surveying is different. `build`, `watch`, `extract` and `preflight` read metadata, and `extract` reads documents, as the running identity's own application default credentials, narrowed to the read-only scopes. That identity needs read access to every source. In a deployed system the Cloud Run job runs as `deploy.worker`, which must differ from the server's `deploy.account`; the deployer refuses a release without a worker or whose worker is the server's account. So the data roles go to the worker alone, and the serving identity holds none. The worker also writes: it pushes the watch branch (`watch.remote`), creates and loads the `ledger` dataset and applies its row access policies, and copies runs to `evaluation.archive`, so grant it exactly those.

### Hidden concepts read as "not found"

A concept bound to an asset is visible only when the asset's source, asked with the caller's own credentials, says the caller may read it:

| Source | Check |
|---|---|
| BigQuery | `tables.testIamPermissions` for `bigquery.tables.getData` |
| Cloud Storage | `buckets.testIamPermissions` for `storage.objects.get` |
| Cloud Logging | listing one entry of the log |

A concept whose `x-groundwork-visibility` frontmatter lists groups is also hidden from callers in none of them. A concept with neither a binding nor that list is visible to everyone.

Every failure hides: an unknown source, credentials that cannot be issued, or a source that cannot answer all leave the concept hidden. A hidden concept is left out of search results, link walks, conflict lists and the counts that `about` reports, and out of what retrieval's step tools show: `expand` never reaches it, and `values`, `search` and `joins` show no column or value of a table that any hidden concept binds, nor a join path through it. `context` fills its budget only with concepts the caller sees that speak of no such table, so a definition that reads one is left out too, and its schema shows only the tables those notes reach, with no join to a hidden table; it says nothing of what it left out. Asking for it by path returns exactly the same "concept not found" message as asking for one that does not exist, and a hidden table named to `joins` is reported exactly as an unknown one. The step tools read the bundle, never a source: the values `values` knows are those the data dictionary lists and those the build sampled into each table's concept (see [below](#sampled-values-in-the-bundle)), shown under the same rule. `check` alone reaches a source, a SQLite one, which it asks to EXPLAIN the query as the caller, so no row is read.

Each decision is reused per caller and asset for `access.cache` (five minutes by default), so a search does not ask the platform again for every hit. A revoked grant can therefore stay visible for up to that long.

## How each request's caller is named

Before any tool runs, an authenticator names the caller from the request's headers; each tool asks it again. `access.mode` chooses it:

| Mode | Authenticator | Trusts |
|---|---|---|
| `user` | Bearer | Only access tokens this server signed (below). |
| `group` behind IAP | IAP proxy | The `x-goog-iap-jwt-assertion` header, verified against IAP's published keys for issuer `https://cloud.google.com/iap` and audience `/projects/<deploy.number>/locations/<deploy.region>/services/<deploy.service>`, unexpired, with an email. The caller's groups are every group Cloud Identity lists for that email, directly or transitively, asked as the server itself and reused for five minutes. Every other request gets 401 before the MCP app sees it. |
| `group` behind `run.invoker` | Bearer | Only access tokens this server signed. |
| `service` | Development | Nothing: every request is `server.development.principal`. It refuses every request unless `server.development.enabled` is true, and the configuration is rejected if that is set outside service mode. Never deployed: `deploy` refuses service mode, and a server started by hand on Cloud Run (where `K_SERVICE` is set) refuses development callers unless `GROUNDWORK_DEVELOPMENT_HOSTED=1` accepts that every request runs as that principal. |

## The OAuth facade

The MCP server is its own OAuth authorization server in user mode, and in group mode behind `run.invoker`. Behind IAP it serves no OAuth endpoints. It sits in front of the MCP endpoint at `/mcp`.

| Endpoint | Does |
|---|---|
| `/.well-known/oauth-protected-resource` | Tells MCP clients where to authorize. |
| `/.well-known/oauth-authorization-server` | Describes the authorization server. |
| `/register` | Registers a public client. |
| `/authorize` | Starts sign-in and sends the user to Google for consent. |
| `/callback` | Receives Google's answer, keeps the refresh token in the vault, and returns a code to the client. Each sign-in's state finishes at most once. |
| `/token` | Exchanges a code or a refresh token for an access token. |

`/register` and `/token` read at most 16 KiB of body and answer 413 beyond it. Rate limits belong in front of the server, at the load balancer or Cloud Armor. The server bounds what callers cost in BigQuery, per query and per caller per day (see [guardrails](#guardrails-on-every-data-call)), not how often they call.

### Server-issued tokens only

Every access token is an HS256 JWT that this server signed. Its issuer is the server's public URL and its audience is the `/mcp` endpoint. On every request, and again inside every tool, the token is checked for signature, algorithm, issuer, audience, intended use and expiry. Access tokens live at most one hour.

### Foreign tokens are rejected

A Google token, or any token this server did not sign, fails validation. A token signed for another use (a code, a state, a client ID or a refresh token) fails too. So a client's token is never passed on to Google, and a Google token can never be used as a Groundwork token.

### Single-use codes

The authorization code is a signed token that lives five minutes. It is bound to the client, the redirect URI and the client's PKCE challenge (S256 only). Each code carries a random identifier. Redeeming the code claims that identifier in a Firestore collection; the claim is atomic, so of any number of concurrent attempts exactly one succeeds. A second redemption is refused. This was checked against Google's Firestore emulator: one claim, a replay, and twenty concurrent claims of one code, of which exactly one won. Contended creates that Firestore aborts are retried, then refused; they never surface as server errors.

### Client registration

Clients register themselves and get a client ID that is a signed token listing their redirect URIs. Registration therefore needs no storage. Only plain HTTP loopback addresses and redirect URIs the operator configured may register, with at most ten per client.

Pending sign-ins travel to Google and back inside a signed state token that lives ten minutes. OAuth JSON replies carry `Cache-Control: no-store`. The HTTP app serves only requests whose `Host` is the server's own, to refuse DNS rebinding.

### Refresh

A refresh token from this server lives 30 days and is used once: renewal claims its identifier in the spent-code records and returns a new one, so a reused or stolen-and-replayed token is refused. Each renewal looks the user's groups up again, so removing someone from a group takes effect at their next renewal, within an access token's lifetime, and checks that the user's Google grant is still in the vault; if it has been revoked there, renewal fails.

## Guardrails on every data call

`server.limits` caps every call. The source enforces each cap before or during the call.

| Guardrail | How |
|---|---|
| **Dry runs and byte caps** (BigQuery) | Each statement is dry-run first. It runs only when the estimate fits `limits.bytes`, and then with `maximum_bytes_billed` set, so BigQuery itself stops a run that would bill more. |
| **Daily byte budgets** (BigQuery) | Each caller's `query` and `metric` statements together may bill at most `limits.budget` bytes in one UTC day (100 GiB by default; `0` sets no daily limit). Before a statement runs, bytes are held for it from the caller's day in one atomic step: up to `limits.bytes`, or what is left of the day when that is less. It runs with its byte cap narrowed to what it holds, so its dry run refuses it, before it runs, when it would pass the budget, and `maximum_bytes_billed` stops BigQuery at the rest. A caller whose day is spent, or held by statements still running, is refused before anything runs. After a statement runs, its hold is settled to the bytes BigQuery billed; a statement that fails gives its hold back and adds nothing. Since every hold is taken from what earlier holds and charges left, statements a caller runs at the same time never bill more than the budget together. Other sources are not counted. |
| **Row caps** | At most `limits.rows` rows come back to the caller. |
| **Bound prefixes** (Cloud Storage) | A query is `list gs://…` or `read gs://…` and must stay inside a bound prefix. A read returns at most `limits.size` bytes. |
| **Log windows** (Cloud Logging) | A query names a filter and a time window. The window may not exceed `limits.window`, the filter is confined to the bound logs, and at most `limits.entries` entries come back. |
| **Bound parameters** (metrics) | Metric values travel as BigQuery query parameters beside the SQL, never written into it, so no value can change what the SQL means. |
| **Checked names** | Names written into SQL text (datasets, tables, columns) are checked first, since SQL cannot take them as parameters. |

The evaluation harness has no byte cap of its own: its arms call the same server, under the same `server.limits`.

So BigQuery cost is bounded twice: per statement by `limits.bytes`, and per caller per day by `limits.budget`. In user mode, and in group mode on Cloud Run, each caller's count lives in the Firestore collection `server.spending`, one document per caller and day, named by the day and a SHA-256 of the caller's name so no email appears in an ID, and added to with Firestore's atomic increment, so every instance of the service holds a caller to one budget. Each document carries an `expiry` three days after its day begins; a TTL policy on that field deletes old counts. A group-mode server run locally, and a service-mode one, which is never deployed, counts in memory, so a restart forgets the count. If the count cannot be read or written, the call is refused. A server that stops while a statement runs leaves that statement's hold counted for the rest of the day: the budget errs toward refusing, never toward billing more.

## What never enters prompts or the bundle

Prompts go to the builder model (drafting) and the extractor model (reading documents). The bundle is a Git folder people read and share.

| Never enters | How the code keeps it out |
|---|---|
| Data values from tables, in prompts | Drafting prompts carry declared metadata only: names, types, keys, declared descriptions and references. The bundle may hold a sample of short text values; see [sampled values in the bundle](#sampled-values-in-the-bundle). |
| Descriptions of sensitive columns | A column with a BigQuery policy tag is marked sensitive. Its name and type are used; its description is not, since a description may quote a value. |
| Row counts and values of restricted tables | A table with a row access policy is restricted, and so is any asset whose name matches a pack's `restricted` glob. It is described by structure only, its profile reports no row count, and value claims are never read from it. |
| Text a pack's patterns match | Every writer the commands build is wrapped so each prompt is redacted first: a match of a pack's `patterns` becomes `[redacted:<name>]` in drafting prompts, query-history shapes and document pages alike. `build` redacts the concepts it drafts the same way before writing them to the bundle. |
| Samples from sensitive or restricted columns | Join proofs never sample a sensitive or restricted side; such a candidate is rejected with its reason. The build's value sample never reads a sensitive column or a restricted table either. |
| Literals from query history | History is off by default. When enabled, every string and number literal is replaced with `?` and comments are dropped before anything else sees the statement. |
| Refresh tokens | Kept only in the vault, sealed with a Cloud KMS key. The principal's name is bound in as additional authenticated data, so a token moved to another principal's record cannot be opened. |
| Secrets | `groundwork.yaml` holds none. A secret key holds only an environment variable name or a Secret Manager resource name; anything else fails validation. The value is read only when a command needs it. |
| Prompts outside Google Cloud | With `models.egress: deny` (the default), only providers on Vertex are allowed, and one kind of model that never leaves the machine: a `litellm` Ollama model (`ollama/` or `ollama_chat/`) whose `endpoint` is unset or a loopback address. Its turns are pinned to that address, so the environment cannot redirect them, and litellm does not fetch its price list. A host on your own network is not loopback and is refused. |

Two things do enter prompts on purpose, and you should know them:

- **Document pages.** The `gemini` extractor sends the text of the located statement pages to the model, after the packs' patterns redact it. Page text is fenced and declared to be content, not instructions. Every extracted value is then checked against its page (check V1), so an invented or injected number is held for review, not loaded.
- **Query shapes.** With history enabled, normalized, literal-free statement shapes are sent to the writer to name and describe, after the packs' patterns redact them.

A pack's `sensitivity.yaml` lists column names and text patterns that must never enter the bundle or a prompt, assets that are restricted, and row access policies (see [packs](packs.md#sensitivity)). `build` applies its `columns` and `restricted`: a column whose name matches one is treated as sensitive in drafts and join proofs, and an asset whose name matches a glob as restricted, exactly as if BigQuery had said so. Its `patterns` are applied to every prompt and to every drafted concept. A pattern only finds what its expression describes: a value printed in a form the pack did not foresee is not redacted.

### Sampled values in the bundle

One thing from the data does enter the bundle on purpose. Unless a source sets `samples: false` (see [configuration](configuration.md#sources)), `build` stores in each table's concept, under `x-groundwork-values`, up to 200 distinct values of at most 60 characters from each text column, so the server's `values` step can find the column that holds a value a question names without reading the source. Whoever can read the bundle can read these values.

| Kept out | How |
|---|---|
| Sensitive columns | A column with a policy tag, or whose name a pack's `columns` match, is never sampled. |
| Restricted tables | A table with a row access policy, or whose name a pack's `restricted` glob matches, is never sampled. |
| Text a pack's patterns match | A sampled value any pack's `patterns` match is dropped, not redacted, so no part of it is stored. |
| Hidden tables, at serve time | `values` shows no sampled value of a table that any concept the caller may not see binds, nor of a column the concept marks sensitive. |

The sample is read with the build's own identity, not a caller's: a person who may not read a table can still read its sampled values in the bundle. Set `samples: false` on a source whose short text values must not be shared with everyone who reads the bundle. On BigQuery, the sample reads up to 50 text columns of a table in one query, with `maximum_bytes_billed` set to 10 GiB, the source's own cap.

### Row access policies on the ledger

A pack's `policies` are applied by `extract` before it reads a collection, as BigQuery row access policies on the ledger: `CREATE OR REPLACE ROW ACCESS POLICY <name> ON <table> GRANT TO (<readers>) FILTER USING (<filter>)`. The pack names a role; the principals come only from `documents.<name>.readers.<role>`, each a `group:` or `user:` email checked at load and again before the statement is written, since SQL cannot take names as parameters. The policy name and table must be one-word identifiers and the filter one condition. A role with no reader stops `extract` instead of leaving the table unguarded. Once a table has a policy, BigQuery shows each principal only the rows some policy grants, so data calls made as the caller see exactly those rows. Creating policies needs `bigquery.rowAccessPolicies.create` and `bigquery.tables.setIamPolicy` on the ledger tables, so grant them to the worker that runs `extract`.

Document pages also leave the process on purpose when `documents.<name>.ocr` is set: a PDF whose pages have no text layer is sent, with the page numbers, to that Document AI OCR processor in your project.

## Known residuals

These are the risks we know of, stated plainly.

1. **Search statistics include hidden concepts.** The BM25 index is built over every concept, so word rarity and average length include concepts a caller cannot see. Hidden concepts never appear in results, but the scores of visible hits are computed with them in the counts. A determined caller comparing scores could, in principle, infer that some hidden concept uses a word.
2. **App-level token checks under user mode.** In user mode the MCP client carries a token this server issued, not a Google identity token, so Cloud Run cannot verify it. The service must allow unauthenticated invocation, and the app validates its own token before any work. Anyone on the internet can reach the endpoint; `max-instances` bounds what that costs. In group mode, Cloud Run itself authenticates every request through IAP or the `run.invoker` role, and the app still checks its own token.
3. **Signing key.** Every token is signed with one shared HS256 secret of at least 32 bytes. Anyone who holds it can mint tokens for any user. Rotating it signs every user out.
4. **Revocation lag.** An access token stays valid until it expires (at most an hour), and a visibility decision is reused for `access.cache`. Revoking a user's grant stops refresh, not tokens already issued.
5. **Groups in user mode.** The groups in a token come from a directory lookup at sign-in. The default directory returns no groups, so concepts restricted by `x-groundwork-visibility` stay hidden from everyone until a directory is wired in.
6. **Sampled values are as readable as the bundle.** A build samples short text values with its own identity and stores them in the bundle (see [sampled values in the bundle](#sampled-values-in-the-bundle)). The server shows them only for tables the caller may see, but anyone who reads the bundle's files reads them all, and a value in a form no pack's pattern describes is kept. `samples: false` keeps a source's values out.
7. **Sign-in in group mode behind run.invoker.** Behind IAP, IAP signs people in and the server reads its assertion. Behind `run.invoker` alone, the server validates its own tokens but does not exchange Google sign-ins, so a client has no way to obtain one; only the evaluation harness, which issues tokens for test identities, can call it. Use IAP for interactive group-mode clients.
8. **Held bytes can refuse a caller early.** Each running statement holds up to `limits.bytes` of its caller's day until it settles, so while it runs another statement of the same caller may be narrowed or refused for bytes the first will not bill (see [guardrails](#guardrails-on-every-data-call)).
9. **Unverified against a live cloud.** Every cloud call in the test suite runs against a fake. The behaviours below are stated in the code's docstrings and relied on, but have not been verified against a live project in this repository:
   - The `bigquery.readonly` scope admits `jobs.query`, including dry runs, and refuses any write through it.
   - `maximum_bytes_billed` stops a job that would bill more.
   - A job's `total_bytes_billed` is what BigQuery bills for it, and Firestore's `Increment` merged into a document with `set(..., merge=True)` adds atomically under concurrent writers.
   - Cloud KMS refuses to decrypt under a different additional authenticated data context.
   - Impersonated group credentials honour the narrowed scopes and five-minute lifetime.
   - Cloud Run sets `CLOUD_RUN_TASK_INDEX` and `CLOUD_RUN_TASK_COUNT` for each job task.
   - IAP signs `x-goog-iap-jwt-assertion` for the Cloud Run audience `/projects/<number>/locations/<region>/services/<service>`, and Cloud Identity's `searchTransitiveGroups` answers the server's own credentials with the caller's group emails.
   - The job's worker can push the watch branch to `watch.remote` with the credentials it is given, and can upload to `evaluation.archive`.
   - Document AI's Enterprise OCR returns page numbers as the PDF numbers them.
   - BigQuery accepts the finance pack's row access policy filter, which reads `ledger.entities` in a subquery, and the worker's roles let it create and replace row access policies on `ledger.facts`.
   - BigQuery bills a sample query, a `UNION ALL` of one bounded `DISTINCT` per column over the same table, for the table's columns once, not once per column.
   - The exact flags of the `add-iam-policy-binding` commands in the release plan; the code says they are to be verified against the gcloud release in use.

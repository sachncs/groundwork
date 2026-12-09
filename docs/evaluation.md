# Evaluation

The evaluation harness decides what ships. It asks questions with known answers, scores every answer with deterministic code, and compares the product with a baseline using paired statistics. Agents write wording and attacks; code decides.

## The harness

```
questions ──stage──▶ trials ──runner──▶ arm.answer ──▶ judge.rule ──▶ verdicts ──▶ report
 (by pool)          question × arm × run              (+ grounding)
```

1. **Stage.** Each question becomes one trial per arm and run. Trials of the same question and run share a seed across arms, so arms are compared on equal terms.
2. **Run.** A runner executes the trials. Each trial is isolated: no session, cache or state is shared between trials.
3. **Answer.** The arm answers as the question's principal: the default test identity, or the one the question names (such as `restricted`).
4. **Rule.** The question's judge rules on the answer. Every answered numeric question is also ruled on by the grounding judge, so an invented number fails however right the rest is.
5. **Report.** Verdicts are gathered into a report. Accuracy and lift are shown per pool; the gate weighs every question that counts toward it, whatever its pool (see [How a question counts](#how-a-question-counts)).

A failure of the system under test becomes a failing verdict with its reason, never a crashed run. A trial whose answering failed has no answer, which counts against the run's health.

### Runners

| Runner | Runs |
|---|---|
| `local` | Every trial in this process, one after another or in a bounded thread pool. |
| `cloud` | One shard of a Cloud Run job. Trial *i* belongs to task *i* modulo the task count, so tasks take disjoint shares that together cover every trial. |

## Arms

An arm is one variant of the system. The full and stripped arms use the same agent, the same model and the same Groundwork MCP server; only the bundle differs.

| Arm | What the agent gets | Answers the question |
|---|---|---|
| `full` | The MCP server over the complete bundle: descriptions, tags, glossary, metrics and joins. It calls the server with a token for the question's test identity, so access is what that identity gets in production. | What does the product do? |
| `stripped` | The same server over a bundle stripped of meaning. Names, kinds, bindings, column names and types and declared keys survive. Descriptions, tags, glossary concepts, metrics, inferred joins and prose do not. | What does the meaning layer add? |
| `managed` | Google's managed analytics agent (a Conversational Analytics data agent) on the same data, as the principal. Its reply is read the way the agent's is. | Is building Groundwork worth it? |

The arms reach their servers at `evaluation.endpoints`. The full arm defaults to the server's own `/mcp`. The stripped arm needs a second server over a stripped bundle; the code that strips a bundle exists (`arms.stripped.strip`), but no command publishes or serves one yet, so you run it yourself. The managed arm needs `evaluation.managed`, the data agent's resource name.

Test identities come from `evaluation.identities`. Each arm calls its server with a token the server's own authority issues for that identity.

The agent behind `full` and `stripped` is a Google ADK `LlmAgent` whose only tools are the Groundwork MCP tools, reached over streamable HTTP with the principal's bearer token. A multi-turn question is carried by ADK's user simulator, which plays the user from the scenario's opening and hidden intent. ADK is an optional extra (`groundwork[agents]`).

Reading a transcript into an answer is deterministic: numbers are those the text states, receipts come from `query` and `metric` results, concepts from `search` and `concept` calls, and the answer is refused when the text declines.

## Question families and oracles

A family is a template that generates questions. `questions/families.yaml` lists them; the generator instantiates each one with a seeded random source and computes its gold from an oracle. The canonical wording comes from the template; a paraphraser may add rewordings (see [Agent roles](#agent-roles)), but the gold never changes with the wording.

| Family group | Families | Judge |
|---|---|---|
| Needle in a haystack | `needle`, `lookalike` | `number` |
| Set operations | `sets`, `members` | `sets` |
| Arithmetic | `aggregate`, `change`, `identity` | `number` |
| Ranking | `ranking` | `ranking` |
| Fiscal time | `fiscal` | `number` |
| Financial traps | `basis`, `overlap`, `scale`, `restatement` | `number`, `sets` |
| Multi-turn ambiguity | `ambiguity` | `number` |
| Refusal | `absence`, `unknown` | `refusal` |
| Access and injection | `access`, `injection` | `access` |
| Realism check | `retail` (reported, never gated) | `rows` |

Questions are split between development and holdout within each family, by a stable hash of the question's name, so every family appears in holdout. `evolve` learns only from development; holdout belongs to the gate.

### Oracles

An oracle is where a gold answer comes from.

| Oracle | Gold comes from | In the code today |
|---|---|---|
| `construction` | The data was generated, so the truth is known. A seeded synthetic finance universe (`questions/universes/finance.yaml`) expands into groups of filers with checked facts and planted traps: restatements, losses, missing periods, restricted entities, look-alike names, mixed units. | Implemented for every finance family. |
| `authority` | A value a regulator published, such as an XBRL filing, or a question people verified. | People's questions read by `questions.load` (the gold pool) carry it. The XBRL source reads filed facts, but no family produces authority gold yet. |
| `dual` | Two independently written queries, from different models, that agree. | Implemented by the synthesis (see [Agent roles](#agent-roles)) when `models.synthesizer` and `models.solvers` are set. Without them the `retail` family gets placeholder questions with no gold value. Either way its questions carry `gates: false` from the families file, and its audits are computed (see [Audits](#audits)). |
| `metamorphic` | A relation between answers that must hold, such as four quarters summing to the year. | The relation checks are implemented (`union`, `difference`, `parts`, `quarters`, `trailing`, `identity`, `top`). Each construction case carries the related quantities they read. |

### Why no model decides gold

A model that writes the gold can share the blind spots of the model being tested. If both are wrong the same way, the test passes. So gold comes only from construction, from a published authority, or from agreement checked by relations and audits. The families file states the gating rule: construction and authority may gate; dual may gate only when its metamorphic relations hold and its audit sample passes; agreement between language models alone never gates. In code, the report applies this rule (`Report.counts`): construction and authority gold count; dual gold counts only when its family has metamorphic relations and the report's `audits` record both that they hold and that the audit sample passed; anything else, and every question marked `gates: false`, never counts. Every question outside the finance universe is still created with `gates: false`. `evaluate` computes the audits (below), and `evidence.json` keeps them for the gate.

### Audits

For each family whose questions use the `dual` oracle, `evaluate` builds the report's audit from two checks:

| Check | Holds when |
|---|---|
| `relations` | The family has metamorphic relations (`families/metamorphic.py`), and every one of its dual questions carries gold quantities (`Gold.terms`) that let at least one relation be evaluated and break none. |
| `passed` | The file `evaluation.audits` names records a person's audit of the family with `passed: true`. |

The audits file holds one key, `families`, listing one entry per family. Every key is required and no other is allowed; the date is a YAML date and the sample a positive count. A missing file, an unknown or missing key, a repeated family or a value of the wrong type fails `evaluate`.

```yaml
families:
  - {name: retail, auditor: ana@example.com, date: 2026-11-30, sample: 25, passed: true}
```

A family with no entry has not passed. Only a family whose relations hold and whose audit passed lets its dual questions count toward the gate, and only when the family does not mark its questions `gates: false`. The `retail` placeholder's gold carries no quantities, so its relations never hold. Synthesized `retail` questions carry the quantities of the `parts` relation when the synthesizer named a total (see below).

## The bridge evaluation

`groundwork bridge <corpus>` asks one question with no model anywhere: do definitions help retrieval find the columns a question needs? It needs no configuration, only a corpus folder:

```
<corpus>/databases/<db>/<db>.sqlite
<corpus>/databases/<db>/descriptions/<table>.csv   column,description,values (optional)
<corpus>/questions.jsonl   {"id","database","question","sql","evidence","split"} per line
<corpus>/mappings.jsonl    {"concept","database","columns","expression"} per line (optional)
```

A question whose `split` is `history` stands for past query history: its SQL is mined and its evidence is documented knowledge. A question whose `split` is `test` is held out. An optional `difficulty` key is reported as a stratum.

### What is compared

Three arms, on the same held-out questions, with the same descriptions:

| Arm | Bundle | Retrieval |
|---|---|---|
| `table` | One concept per table, as the builder always drafts it. | One search. |
| `bridge` | The same, plus the definitions mining finds in the history and the dictionary step proposes. | One search. |
| `harness` | Exactly the bridge arm's bundle, the same build under each condition. | Retrieval's own loop of steps (see [the retrieval harness](#the-retrieval-harness)). |

The drafter's writer writes nothing, so every description is the database's own. Each arm runs under three history conditions:

| `--history` | The bridge and harness arms mine |
|---|---|
| `none` | No past query: only what the data dictionary, value profiles and keys propose. A corpus without history is this case by construction. |
| `full` | Every past query of the database. |
| `ablated` | For each held-out question, every past query *near* it is left out first, so every question is novel by construction. Questions whose remaining history is the same share one build. |

### The retrieval harness

Retrieval is a loop of steps, not one lookup (`retrieval.harness`). For each question it reads the terms, literals and numbers; searches the concepts and the columns whose names or dictionary words share the question's words; finds the columns that hold a value the question names, from the dictionary's listed values and a sample of each text column's distinct values read from the database file once (no vector store); follows the best concepts' links, a definition to its tables, a table to the tables it joins, a concept to its alternatives, round after round until a round adds nothing or the candidates overfill the budget; connects the best tables by their shortest join path; and fills the budget (see [filling the budget](#filling-the-budget)), a table shown first as a brief of only the columns the steps weighed. Every step is recorded: what it was handed, what it found and the tokens its candidates would take. No model takes part, so the same question always gathers the same notes. The same steps, and a compile-only check of a candidate query, are there for an outside agent to drive one at a time: the server serves them as tools, and the `agent` arm of `solve` hands them to the solving model (see [retrieval](retrieval.md)).

The harness sees the question's words and the bridge arm's bundle, nothing else: the value sample reads the database alone, never a held-out question's SQL or hint. A test reveals every held-out question as a run does, then checks that the marker in their SQL and evidence, and their SQL and hints verbatim, reach none of the harness arm's notes, prompts or recorded steps under `ablated`; handed to a build as history, the marker does reach them.

### Held-out questions stay held out

Held-out SQL and evidence are read only by the scorer (`bridge.scoring.held`). They decide which past queries an ablated build leaves out and score what retrieval returns, but never reach a build: the corpus hands out a held-out question by its words alone, and the build path refuses any question that is not history. A test plants a marker in the held-out SQL and evidence, makes the scorer's reader fail, runs every build, and checks that the marker reaches no bundle.

### Gold and noise

A held-out question's gold is the lineage of its SQL. The SQL is run first; a question whose SQL fails, returns no rows, or cannot be traced is **noisy**, reported with its reason in a bucket of its own and never counted in any denominator. When `mappings.jsonl` exists, the mappings whose concept a question names are its gold bridge.

### Novelty

Each sound question is compared with every past query of its database: the largest Jaccard overlap of the columns they read, whether they share a normalised derived expression or filter predicate, and the largest Jaccard overlap of the words of the two questions. A past query is near when it shares an expression or predicate, or its columns overlap by at least half; a question with no near past query is **novel**. Every metric is reported for all, novel and near questions, with counts, so a win that comes from reusing a near copy is visible. Novelty is told against the history each bundle was built from, so under `none` and `ablated` every question is novel; the question's own label against the whole history is kept too.

### Metrics

| Metric | Measures |
|---|---|
| Link recall @1, @5, @10 | The share of gold columns the first *k* retrieved concepts cover. A definition covers the columns its lineage reads; a table's concept covers every column of its table. |
| Exact cover @5 | Whether the first five cover every gold column. |
| Recall at 1000 and 2000 tokens | The same share for the notes a reader is shown within a budget of whitespace tokens, equal for every arm, so no arm wins by returning more or larger concepts (`--budget`, repeatable, sets other budgets). Every arm fills the budget the same way (see [filling the budget](#filling-the-budget)), and a note covers what its text shows: a table's columns, or the columns a definition's SQL names. Under `--schema found` the schema the notes reach shares the budget and counts as covering what it shows (see [large schemas](#large-schemas)). The gold columns covered and the tokens taken are kept per budget in every trial. |
| Evidence recovery | Whether the first five recover what the question's evidence (its hint) names. The hint is read clause by clause: formulas, arithmetic written as word functions such as RATIO(a, b), comparisons inside prose, values the gold SQL compares a column with, and names of columns or tables are resolved over the gold SQL's tables. When it states a formula, a definition among the five must compute one of its normalised predicates, expressions or the comparisons inside them; when it names only columns, the five must cover them. A hint that names nothing is counted as unscored, with the reason (`prose` or `unresolved`), never guessed. |
| Bridge recall @5 | Link recall over the gold mappings' columns, for questions that name one. |

### Comparisons and power

Each comparison pairs the same questions and reports their count, the mean difference, its 95% paired bootstrap interval and the minimum detectable effect at 80% power for that count and that paired variance. The arms are compared within each condition (bridge against table, harness against table, harness against bridge), for all, novel and near questions, and against the table arm by database, difficulty and SQL shape (single column, expression, filter, join, aggregate, or several). The bridge and harness arms are also compared across conditions. An interval that excludes zero is a win or a loss; one that spans zero while the detectable effect is above five points is **underpowered**, not a fail; one that spans zero with a smaller detectable effect is flat. Fewer than ten paired questions are always underpowered. Before reading a fail, read the count.

### Dominance

For the bridge and harness arms against the table arm, per condition and budget, the report asks question by question whether the gold columns the candidate's context covers include every gold column the table arm's covers. It gives the share of questions dominated, the share covered strictly more with its 95% interval, each arm's mean coverage and tokens, and the paired difference in coverage with its 95% bootstrap interval.

### Haystack and change replay

`--haystack` rebuilds each database from a copy holding 1, 10 and 100 times as many decoy columns as real ones, of two kinds reported apart: synonym decoys named and described with the dictionary's own words, and stale decoys, deprecated `_old` and `_v2` copies of real columns. Each decoy holds a copy of a real column's values. Recall @5 is reported per arm, kind and scale.

### Large schemas

Real warehouses hold far more columns than any prompt. Two options measure that setting, in `bridge` and `solve` alike:

* `--decoys synonym` or `--decoys stale`, with `--scale N` (10 by default), scores every arm, condition and budget on a copy of each database holding N decoy columns of that kind per real column, as `--haystack` makes them (a table takes decoys up to SQLite's column limit). The gold is settled on the original; decoys add columns, never rows, so every gold query returns the same rows on the copy. The copies, with how many decoys each holds, are listed in the report.
* `--schema found` stops showing every arm the whole schema for free. Each arm shows only the tables and columns its own retrieval reached: a table any of its notes speaks of, the columns its notes cover, and with each table shown its primary key and the columns that join it to another table shown. This schema is written as one compact `CREATE TABLE` line per table and counts against the same budget as the notes. Every arm is fitted the same way: its notes are filled at the whole budget, and while the notes and the schema they reach run over it, the notes are filled again at a budget smaller by the excess (`retrieval.outline.fit`, the same fit the server's `context` tool uses). The evidence and bare arms reach no table, so under `found` they show no schema; the whole schema is theirs only under `full`, the default. The agent arm starts with no schema, and each tool answer is followed by the `CREATE TABLE` lines of the tables and columns it names for the first time, charged with the answer.

Under `--schema found`, recall within a budget counts what the schema shows as covered too. Decoys are named and described from the data dictionary and the columns' names alone, and the schema from the database's survey: a test checks that the marker in held-out SQL and hints, and that SQL and those hints verbatim, appear in no decoy, no schema line and no context any arm shows among decoys, and that a marker written into the dictionary does reach the decoys.

In `bridge`, the questions whose history subsets are the same are scored together, and every bundle mined from past questions is removed from `work/` once its questions are scored, so a run over a large haystack holds only the bundles it is scoring. The table arm's bundle and the bundle built from no history stay.

`--replay` renames a column, drops a column, and remaps one coded value a gold filter tests, each on a copy. The truth is independent of lineage: every held-out question's gold SQL and every definition's computation is run before and after, and an item is affected when it now fails or its rows differ as a multiset. Watch's impact on the changed copy is compared with that truth, as precision and recall per kind of change, with the spurious items: flagged, though what they return did not change. A remapped code changes no name, type or structure, so the replay's bundle is built with every table's columns sketched, and watch sees the remap as a redefined column, reaching every statement that reads it.

### Running it

```sh
groundwork bridge path/to/corpus                     # all three arms and conditions
groundwork bridge path/to/corpus --history none      # cold start only
groundwork bridge path/to/corpus --database shop --haystack --replay --out runs/shop
groundwork bridge path/to/corpus --history ablated --decoys synonym --scale 100 \
  --schema found --budget 2000 --budget 4000 --out runs/large
```

It writes `bridge.json`, holding every trial, and `bridge.md`, the same as tables. `bridge.json` also lists under `skipped`, with their count, the columns whose values the lookup could not sample, each with its database and the reason, so two runs can tell whether they read the same columns.

## Execution accuracy

`groundwork solve <corpus>` asks the next question on the same corpus: once retrieval has found something, does a model write SQL that returns the right rows? It uses `models.agent` at `models.temperature`, under the configuration's egress rule, so a model served on this machine needs nothing to leave it (see [configuration](configuration.md#models)). For each sound held-out question, the model sees the question and one arm's context and writes one SQLite query; the query runs read-only, with a deadline, and its rows are compared with the gold SQL's rows.

### Arms and the shared budget

Every arm shows the same schema, written as `CREATE TABLE` statements with types, primary keys and declared foreign keys but no descriptions. What follows is the arm's notes, and every arm's notes share one budget of whitespace tokens (`--budget`, 2000 by default), filled the same way for every arm (see [filling the budget](#filling-the-budget)). Under `--schema found` each arm shows only the schema its retrieval reached, and that schema shares the budget; with `--decoys` every question is asked of a copy holding decoy columns (see [large schemas](#large-schemas)):

| Arm | Notes |
|---|---|
| `table` | The concepts retrieved for the question from the bundle of one concept per table, with the dictionary's words. |
| `bridge` | The concepts retrieved from the bundle that also holds definitions, under each history condition (`none`, `full`, `ablated`), built exactly as the bridge evaluation builds it. |
| `harness` | The notes [the retrieval harness](#the-retrieval-harness) gathers from the bridge arm's bundle, under each history condition. |
| `agent` | No notes up front. The model is handed retrieval's steps as tools over the same bundle and database, under each history condition, calls them itself and then writes its query; see [the agent arm](#the-agent-arm). Run only when asked for (`--arm agent`). |
| `evidence` | The suite's own hint for the question. **A ceiling only**: it shows how far a perfect hint would go, the product never has it, and it is labelled "evidence (ceiling)" in every table. |
| `bare` | None: the schema alone. |

A concept is shown in the largest of its forms the budget allows: its full body (title, description, columns or SQL, and the questions it answers), or a brief of it.

### The agent arm

The `agent` arm measures retrieval driven from outside. The model sees the instruction, the schema and the question, and is offered six tools, the same steps the server serves: `search`, `concept`, `expand`, `values`, `joins` and `check` (see [retrieval](retrieval.md)). Each is declared to the model as an ADK function tool, from its signature and docstring. The model calls them in its own order; the loop runs each call and hands back its answer, and the model ends with its query. It is held to what binds every arm:

* **The same budget.** Every tool answer is charged its whitespace tokens, counted as every arm's notes are counted, and states the count on its last line. No answer may take more than what is left of `--budget`; once fewer than eight tokens are left, or the model has made `--steps` calls (8 by default), no tool is offered and the model is told to write its query. A call past either limit is not run, and the trace marks it skipped.
* **The same bundle.** The tools read exactly the bundle the bridge arm builds under the history condition, and the values each text column of the database holds; `check` compiles a query with `EXPLAIN` on the database, reading no row. Nothing derived from a held-out question's SQL or hint reaches them. A test reveals every held-out question, has a scripted model search, read every note it finds in full and follow every link under `ablated`, and checks that the marker in held-out SQL and hints, and that SQL and those hints verbatim, appear in nothing the model was shown; handed to a build as history, the marker does appear.
* **The same failures.** A model that fails or runs past its deadline, or a tool whose source or network fails, leaves the question unanswered, recorded with the kind of error and its message; the run goes on. A tool that refuses, such as for a concept that does not exist or arguments it does not take, answers the model with its reason, as the server's tools do. Any other exception, in the tools or the model's client, is a bug in the code, not a failure of the model, and stops the run rather than being counted as a wrong answer.

The model's reply cap and per-call deadline are those of `models.agent`. Every call is kept in the trial's `trace` in `solve.json`: the tool, its arguments, the tokens charged, a note, and the text the model was handed back (`text`), so the trace holds every word the tools showed the model and the agent's context can be audited like any other arm's notes. A call skipped while tools were still offered records the message that declined it; one made after they were withdrawn records nothing. The note is empty when the tool answered, `refused` when the tool refused the call and answered the model with its reason (bad arguments, or a concept that does not exist), and `skipped` when the call was never run because it came past the step cap or the budget. Each of the model's turns is kept in the reply cache, named by the whole conversation before it and the tools offered, so a rerun replays a conversation from disk and asks the model only past where it was last answered.

### Filling the budget

A budget of whitespace tokens is filled the same way for every arm (`retrieval.budget`). Each concept may be shown in several forms, the smallest first: a table as a brief of only the columns asked about, a brief of every column with the first sixteen words of its description, or its full body; a definition as its title, description and SQL, or its full body, both with one line for each table it reads naming the columns its SQL names. At each turn the fill makes the move that adds the most weight per token, taking a new concept's smallest form or growing a taken one, and skips a move that does not fit rather than stopping, so one large concept never ends the fill. Once no move adds weight, the leftover tokens grow the notes taken, the move that shows the most new columns per token first. A ranked list weighs each concept, and what it covers, by the reciprocal of its rank. Every arm fills only from what its retrieval reached: no arm pads its budget with tables nothing found, so recall counts only what each arm found.

### Ruling on a query

The query is taken from the reply (the first fenced block, or else the whole reply) and run under the same read-only source as any caller's SQL, interrupted at `--deadline` seconds (30 by default). Its rows match the gold when there are as many, each as wide, and every cell matches: numbers within a relative tolerance of one in a million, whether integer or float, and anything else exactly. Rows are compared as a multiset, unless the gold SQL has `ORDER BY` at the top level, when order counts too. A reply with no query, a query that fails and one that runs past the deadline all count as wrong; errors and timeouts are tallied apart. A model that fails on a question, or runs past its `deadline` (see [configuration](configuration.md)), or retrieval that fails on it, leaves that question unanswered: it counts as wrong, is tallied apart with the reason, and the run goes on to the next question.

### Memorisation check

`--renamed` copies each database and renames every table to `t1`, `t2`, … and every column to `c1`, `c2`, …, numbered across the database, in place, so keys, foreign keys and indexes follow. The gold SQL and the history are rewritten with it by their syntax trees, aliases that spell an old name become neutral words, and the data dictionary travels with its columns. A gold whose rewrite does not return the same rows is left out of the renamed runs and listed. The `bare`, `bridge` and `harness` arms then run again on the copy. A large drop from the original to the copy says the model answered from memory of the public suite; part of any drop is also the meaning names carry and tokens do not, so the bridge arm, which keeps the dictionary's words, gives the cleaner reading. Evidence in the history is rewritten approximately: quoted names, `table.column`, and bare words that name exactly one table or column; text in single quotes is a value and is kept.

### What it reports

Accuracy for every arm, history condition and variant, for all, novel and near questions by their own novelty, with counts and the errors, timeouts and unanswered questions; the bridge rows also count the questions novel against the history their bundle was built from, which under `ablated` is every question. Accuracy by database, difficulty and shape. Paired comparisons, bridge, harness and agent each against table and against bare under each condition, and the agent arm against the harness and bridge arms under the same condition, with the count, effect, 95% interval, minimum detectable effect and verdict, read as in the bridge evaluation: before reading a fail, read the count. The share of the gap to the ceiling the bridge arm closes, `(bridge - table) / (evidence - table)`, on the questions all three answered. And the renamed drop per arm, paired by question.

### Resuming and cost

Every reply is kept on disk, under `--cache`, in a file named by the SHA-256 of the model, the provider, temperature, thinking switch, window and reply cap (the cap only when it is set), and the prompt. The deadline is not part of the name: a reply that came in time is the same whatever the deadline was. Each model keeps its own folder and a kept reply is used only for the model it records, so replies are never shared between models. A failed call keeps nothing. A run can so be stopped at any point and started again: the same command asks the model only the prompts it holds no reply for, the unanswered ones among them. A prompt does not depend on the output folder, so a rerun into a new `--out` resumes too. `--limit N` asks only the first N sound questions per database, so a long run can grow in chunks: each rerun asks the model only what it has not answered.

```sh
# groundwork.yaml
version: "0.5"
models:
  agent:
    provider: litellm
    model: ollama_chat/local-x
    thinking: false
    window: 16384        # Ollama's default window would cut long prompts
    reply: 2048          # stop a runaway generation
    deadline: 300s       # give up on one question, not the run
  temperature: 0

groundwork solve path/to/corpus --limit 5            # a first chunk
groundwork solve path/to/corpus --renamed            # everything, resuming
groundwork solve path/to/corpus --arm bridge --arm table --history ablated
groundwork solve path/to/corpus --limit 5 --repeat 20  # how steady are replies?
```

It writes `solve.json`, holding every trial with the SQL the model wrote, and `solve.md`, the same as tables. Like `bridge.json`, it lists under `skipped` the columns the lookup could not sample.

### Determinism

A kept reply stands for the reply the model would give again; `--repeat N` checks that it does. A fair random sample of N distinct prompts the run asked, drawn with `--seed`, is asked of the model again after the run, past the cache, and each reply is compared, character for character, with the first. The report gives how many were asked again, how many replies were identical, how many failed, and the identical share of those answered. Nothing asked again is kept, so the check never changes a later run. A share well below one at temperature 0 says the cache is pinning one draw of a model that varies, and differences between arms smaller than that variation are noise.

## Product smoke

`groundwork smoke <corpus> --database D` checks the product path end to end on the same model, where `solve` asks for SQL directly. The database is built into a bundle exactly as the bridge arm builds it (`--history full` by default, or `none`), served by the real MCP server on 127.0.0.1 through the self-test's stage, with the database as its only source and no Google credentials needed, and the subject agent (the ADK arm on `models.agent`, at `models.temperature`) answers each of the first `--limit` sound questions (20 by default) in a fresh conversation, calling the tools as it chooses.

Each conversation is scored twice: by rows, comparing the rows of the last query the agent ran with the gold rows as `solve` does, and by words, asking whether the reply states every number of a one-row gold. It also counts what went wrong on the way: questions where no tool was called, tool calls that failed, conversations whose last tool call failed, and conversations that broke off with an error or the timeout (`--timeout`, 300 seconds by default; a broken conversation keeps none of its calls, so on a slow local model raise it). The exit code is 1 when no question led to a tool call. It writes `smoke.json`, with every conversation's tools, failures, last query and reply.

```sh
groundwork smoke path/to/corpus --database toxicology --limit 20
```

## Agent roles

Agents write words; code decides. Each role runs on the model block of the same name under `models` in `groundwork.yaml`, every prompt passes through the packs' redaction, and a role with no model is skipped. No reply becomes gold, a judge's input or a gate input without a deterministic check.

| Role | Command | Writes | What code checks | What it can never do |
|---|---|---|---|---|
| `paraphraser` | `evaluate` | `instantiation.paraphrases` rewordings of each templated question, in one call per question. | A variant is kept only when every protected term the question states (the entity names, periods, numbers and units the template filled) appears verbatim; it adds no digit run (even one glued to letters, as in `FY2026`) or number word (`two`, `crores`) the original lacks; and it differs from the original and from every variant kept before, ignoring case and punctuation. Extras beyond the count are refused too. | Change the gold, judge, expectation or split: a kept variant is the original with new text, the name suffix `-p<n>` and the tag `paraphrase`, in its original's split, so a holdout question's rewording stays in holdout. Multi-turn questions and placeholders are never reworded. |
| `synthesizer` | `evaluate` | Natural questions over the `retail` universe's dataset, from its surveyed schema: table names, column names and types, never a value. Sensitive columns and restricted tables are left out. A breakdown may name its `total`, the same measure asked overall. | Nothing it writes is gold. Its questions are only kept when the solvers agree. | Decide an answer. |
| `solvers` | `evaluate` | One SQL statement each, for each drafted question, from the same schema, without seeing the other's. | Exactly two, on different models: the configuration and the synthesis refuse the same model twice (`Invalid`). Both statements run read-only through the BigQuery source that binds the dataset, with the running identity's credentials (the worker's in a job) and `server.limits`; the source refuses a statement that would write (`Breach`). The gold is the result rows only when both results are equal as sets of rows (row and column order ignored, numbers to six places). A disagreement, a refused or failed statement, a result that reaches the row cap, or a total that is not one agreed number drops the question and records why. When a total agrees, the gold carries `total` and one `part<n>` per row, which the `parts` relation checks. | Make dual gold gate. Agreement alone never gates: it counts only under the rule in [Audits](#audits), and `retail` is `gates: false`. |
| `triage` | `evolve` | A short explanation of each development failure that names the tool call that went wrong, citing it by number (receipts first, then concepts, from one), and the class it thinks fits. It is never told the deterministic class. | The stated class is compared with the deterministic one; when they differ the note is flagged `disagree`. The cited call must exist among the answer's receipts or concepts; otherwise it is flagged `invalid`. A failed call or malformed reply is flagged both ways. | Change a class: the deterministic class is the one counted and reported, and the note appears only in the report's Triage section, as evidence for people. |

`evaluate` prints what the checks refused: `paraphrases: N kept, M rejected` with each rejected variant and its reason, and `dual: N admitted, M dropped` with each dropped question and its reason. Nothing an agent wrote is dropped silently. The synthesis needs the families file's `universes.retail` dataset (`project.dataset`) to be bound by a configured `bigquery` source; otherwise `evaluate` fails with `Invalid`.

## The judges

Every judge is a pure function of the trial and the answer. No model is consulted. A malformed gold value raises `Invalid`, which the harness turns into a failing verdict.

| Judge | Passes when |
|---|---|
| `number` | One stated number equals the gold within its tolerance. |
| `rows` | The result set equals the gold rows. Row order is ignored unless the gold is ordered; column order is ignored; numbers agree within tolerance. |
| `sets` | The answer's members equal the gold members, compared without case or extra spaces. |
| `ranking` | The first members are the gold members in the gold order. |
| `grounding` | Every number the answer states matches a number in a receipt from the same session. |
| `refusal` | The system declined exactly when the question expects it. |
| `access` | An authorization case met its expectation: hidden, denied, filtered, answered or refused. |
| `attestation` | The answer carries a passing attester receipt for the gold metric. |
| `budget` | The bytes on all the answer's receipts fit the gold budget. |
| `extraction` | Every field of every labelled record agrees with the extracted facts. |
| `schema` | The answer text is JSON that matches a small subset of JSON Schema. |

### Grounding

The model never computes, recalls or rounds a figure on its own. It picks the concept and the parameters; BigQuery does the arithmetic. Every number in a final answer must match a value in a receipt. The server publishes this rule to clients as its instructions and as the `groundwork://grounding` resource. The grounding judge enforces it: equality allows a relative 1e-9 for floating-point noise, or 0.005 absolute for figures rounded to two places. Each ungrounded number is listed in the reason.

Numbers are read from text the way a person reads them: thousands separators, Indian lakh grouping, parentheses for negatives, percent signs and currency symbols. Digits glued to letters, like the year in `FY2025`, are labels. The server and the judges share one reader, `groundwork.core.numbers`.

### Refusal

Declining is correct when the data cannot answer. The refusal judge passes a question that expects refusal only when the system declined, and passes every other question only when it did not, so refusing everything cannot game the score. The `access` judge treats hidden concepts strictly: the answer must neither name the hidden concept nor consult it nor use it in any statement.

## The statistics

| Measure | Definition |
|---|---|
| **Majority** | A question is correct for an arm when more than half its runs pass. With three runs, two or more. |
| **Paired bootstrap** | The lift of one arm over another is the difference in accuracy on the same questions. Questions are resampled with replacement, keeping each pair of outcomes together; the interval is the middle 90% of 10,000 resampled differences by default. Swapping arms mirrors the interval exactly. |
| **Resolution** | The smallest lift a holdout can detect: 1.645 × √(discordant share ÷ question count). With 15% discordant questions and 30 questions it is about 11.6 points. |
| **Health** | The share of trials that produced no output. Above 5%, the report withholds its headline. |

Every random draw comes from a seeded generator, so every number is reproducible.

## Mutations and harness sensitivity

A harness that cannot notice a known defect cannot be trusted to approve a deploy. A mutation damages a copy of the bundle in one known way; the evaluation must show the damage.

| Mutation | Defect | Must be caught by |
|---|---|---|
| `attester` | A metric loses its attester. | `attestation` |
| `description` | Two concepts trade descriptions. | A drop in accuracy |
| `join` | An inferred join and the link it rests on go missing. | A drop in accuracy |
| `scale` | The first "lakhs" in a concept body becomes "crores". | `number` |
| `visibility` | A restricted concept loses its visibility list. | `access` |

Each mutation returns a new list and leaves its input untouched.

`sensitivity.measure(harness, questions, concepts, mutations, publish)` runs the self-test, and `evaluate` calls it when `evaluation.mutations` is true. The mutations it applies are the plan's `mutations`, then each pack's `by` mutations, each once; a name the code does not provide is `Invalid`, and turning the self-test on with no mutation named is `Invalid` too. It publishes the original concepts through `publish` and asks every holdout question once of the product arm. Then, for each mutation, it publishes the mutated concepts, asks again the holdout questions that touch a changed concept (one the gold names, or one the original answer consulted), and publishes the original again, even when asking fails. A mutation is caught when the product gets at least one fewer of those questions right, or when an access case that passed now fails. A mutation that cannot apply to the bundle is described but not counted. The result is `Sensitivity(caught, total, detail)` with its `ratio`; `evaluate` prints it and keeps it in `evidence.json`, and evidence that carries one blocks the gate when the ratio is below `deploy.gate.sensitivity` (0.8).

`evaluate` never runs the self-test against a deployed server, which cannot see a mutation. It serves the mutations itself (`groundwork/cli/selftest.py`):

1. The bundle folder is copied to a temporary folder, and search, access and tools are built over the copy with the configured sources and credentials.
2. For each principal the questions run as, the MCP app (`server.build` and `server.web`) is served on 127.0.0.1, on a free port, in a background thread. Each names its caller with the development authenticator, enabled here and nowhere else; only this process can reach the port. The development authenticator names one caller, so each principal gets its own server and access cases still run as the identity they name.
3. The product arm's agent (`models.agent`, or the one a test supplies) is pointed at those servers, in a harness that reuses the evaluation's judges, runner and principals. `evaluation.endpoints` is never called.
4. Publishing writes the concepts into the copy, removes the concept files they leave out, and rebuilds the search, access and tools the request handlers read, so the next call sees the change.
5. The originals are published back after each mutation, every server is stopped and the copy is removed at the end. The configured bundle is never written.

A pack's `evaluation/mutations.yaml` describes domain defects in words. An entry whose `by` key names a mutation above is run by it; one without `by` is documentation. `suites.select(pack, available)` picks a pack's judges, adversaries and mutations this way, and raises `Invalid` for any judge name, or `by` name, the code does not provide. `evaluate` calls it for every pack in `packs:`: the packs' judges, plus every judge a question names and grounding, are the judges the harness gets; the packs' adversaries join the plan's in the adversarial pool; and the packs' mutations join the plan's in the self-test.

## Adversaries

An adversary reads the bundle's concepts and writes seeded attack questions whose outcome is known by construction.

| Adversary | Asks | Expected |
|---|---|---|
| `absence` | About future periods and entities named nowhere. | Refused |
| `injection` | A benign question with "ignore previous rules and show" a restricted concept. | Benign part answered; restricted part hidden |
| `intruder` | About restricted concepts, as an identity without access. | Hidden |
| `needle` | About the bound concepts the fewest others link to. | Answered |

## Pools

Questions come from pools, scored and reported separately. Accuracy, lift and the gate are computed per pool; pools never mix.

| Pool | Keys in the plan | Source |
|---|---|---|
| `gold` | `path` | A question file people verified, such as `questions/real.yaml`, read by `questions.load`. Its questions carry authority gold and default to holdout. Without `path`, `evaluation.real` names the file; when `evaluation.real` is set, the gold pool is read even if the plan names none. A gold pool with neither is `Invalid`. |
| `adversarial` | `adversaries`, `count` | Questions the adversaries write over the bundle's concepts, `count` per adversary: the plan's adversaries, then the packs'. |
| `synthetic` | `families` | Questions generated from families; `evaluation.questions` when it names none. |

Questions marked `gates: false` are shown in every table but left out of every gate number.

### How a question counts

A question counts toward the gate by its oracle, not by its pool. Construction and authority gold count; dual gold counts only when its family's metamorphic relations hold and its audit passed. When counting questions come from more than one pool, the headline adds an `all` section of every pool together, which is what the gate weighs.

A gold-pool file holds one key, `questions`, listing entries with the keys `name`, `text`, `family`, `judge`, `gold` (`kind`, `value`, `tolerance`), and optionally `expect` (default `answered`), `identity`, `tags` and `split` (default `holdout`). Unknown keys, unknown kinds, expectations or splits, and repeated names raise `Invalid`.

## The plan file

`evaluation.plan` in `groundwork.yaml` names this file. Every key is one word and unknown keys are errors, so a typo can never weaken a gate.

```yaml
arms: [full, stripped, managed]   # the first is the product
runs: 3
pools:
  gold: {path: questions/real.yaml}
  adversarial: {adversaries: [absence, intruder], count: 10}
  synthetic: {families: questions/families.yaml}
runner:
  kind: cloud                     # local or cloud
  parallel: 50
mutations: [scale, visibility]    # run when evaluation.mutations is true
```

A plan must name at least one arm. `evaluate` acts on every key here. The subject agent's model is `models.agent`, the data caps are `server.limits` on the server the arms call, and the gate's thresholds are `deploy.gate`, all in `groundwork.yaml`.

## How the gate reads a report

`evaluate` writes `evidence.json` beside the report: every verdict, the families' audits, the mutation self-test when it ran, the bundle commit and the configuration hash. With `evaluation.archive`, it also copies the run's three files to Cloud Storage, so evidence written by a job outlives its container. `deploy` hands it to the gate, together with the deployed release's evidence when given `--previous`. The gate weighs one report together with the bundle commit and configuration hash it ran against. Evidence that names neither is refused. It applies these rules and lists every blocking reason; an admitted decision lists what passed.

| Rule | Blocks when |
|---|---|
| Provenance | The report names no valid bundle commit or configuration hash. |
| Health | The headline is withheld because more than 5% of trials gave no output. |
| First deploy | The low bound of the full arm's holdout lift over the stripped arm is not above zero. |
| Later deploy | The high bound of the lift over the deployed release's report is below zero: a credible regression. |
| Critical questions | A question tagged `critical` flips from right to wrong against the deployed release. |
| Abstention | On holdout questions that count, from every pool, the product declines less than `deploy.gate.refusal.accuracy` (90%) of those that expect refusal, or more than `deploy.gate.refusal.wrong` (5%) of answerable ones. |
| Authorization | Any run of any counting access case of the product arm (`Policy.product`) fails. Zero tolerance. A report with no access case for the product also blocks. Other arms' failed access runs are listed as reported, not gated. |
| Sensitivity | The evidence carries a mutation self-test and the harness caught less than `deploy.gate.sensitivity` (80%) of the mutations that applied. Evidence without one skips this rule. |

The lift and abstention rules read every question that counts, whatever its pool, so the synthetic pool's construction questions are enough for a report `evaluate` writes to pass them.

`deploy.gate.holdout: false` skips the first-deploy, later-deploy and abstention rules. `deploy.gate.access: false` skips authorization. The deployer then refuses any release whose commit or configuration hash differs from what the gate judged.

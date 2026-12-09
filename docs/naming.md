# Naming

Part of `docs/standards.md`. Enforced by pylint and `tools/lint` (§6).

## 1. The rule

**Every name is one word.** That covers packages, modules, classes, methods, functions, arguments, variables, constants, config keys, YAML keys, table columns, CLI commands, MCP tools and file names.

When two words feel necessary, a namespace is missing. Add the module, the class, or the nested key, and the second word becomes context instead of a suffix.

| Two words (wrong) | One word in a namespace (right) |
|---|---|
| `max_rows` | `limits.rows` |
| `period_start` | `period.start` |
| `delegated_user` | `credentials.User` |
| `search_concepts` | `search` (on the concept server) |
| `cloud_run_job` | `runners.Cloud` |
| `question_families.yaml` | `questions/families.yaml` |

## 2. The code narrates a story

Groundwork tells one story, and the names are its words:

> **Sources** are **surveyed**. **Drafts** are **written**, **reviewed** and **published** as a **bundle**. A **server** **answers** **questions** from it. A **harness** **stages** **trials**; **judges** **rule** on each; a **gate** **admits** what ships. A **watcher** **reconciles** the bundle when sources change.

| Code part | Story part | Grammar | Example |
|---|---|---|---|
| package | chapter | noun (plural for families of things) | `groundwork.evaluation`, `groundwork.sources` |
| module | scene | the one thing it defines | `judges/grounding.py` |
| class | character or object | singular noun, CapWords | `Bundle`, `Trial`, `Grounding` |
| method or function | action | verb | `survey`, `draft`, `publish`, `answer`, `stage`, `rule`, `admit` |
| predicate | state | adjective | `concept.stale()`, `trial.passed()` |
| property | trait | noun | `concept.trust`, `verdict.reason` |
| argument or variable | the object acted on | noun; plural for collections | `trial`, `trials`, `concept` |
| constant | a fixed fact | one word, caps | `TIMEOUT`, `LIMIT` |

Read top-down, a module should sound like prose:

```python
from groundwork.evaluation import harness
from groundwork.evaluation.judges import grounding


def evaluate(plan: harness.Plan) -> harness.Report:
    """Stages every trial in the plan and returns the judged report."""
    trials = harness.stage(plan)
    verdicts = [grounding.Grounding().rule(trial) for trial in trials]
    return harness.Report(verdicts)
```

## 3. Lexicon

These are the words of the story. Each has **one** meaning. Add a word only by adding it here, in the same PR.

**Nouns**

| Word | Meaning |
|---|---|
| `source` | a system data lives in (BigQuery, logs, storage, XBRL) |
| `asset` | one thing a source holds (table, log, prefix) |
| `concept` | one OKF file describing an asset or a term |
| `bundle` | the OKF folder in Git |
| `draft` | a concept not yet human-reviewed |
| `trust` | the OKF tier of a concept |
| `definition` | a concept whose computation SQL defines a term over one or more tables |
| `metric` | a certified, attested computation |
| `attester` | the check that proves a metric's result |
| `binding` | the link from a concept to its asset |
| `fingerprint` | the hash that detects change |
| `drift` | a sign, seen at runtime, that a source no longer matches the bundle |
| `sketch` | a summary of one column's values (row and null counts, distinct values and their hash, numbers' bounds), recorded so watch can see the column redefined |
| `lineage` | the table columns a SQL statement reads, by the part each plays |
| `unit` | a reusable piece of a statement (a subset, join path, derived value or aggregate) written as a query of its own |
| `finding` | a unit found without a model, with the phrases people use for it |
| `phrase` | a run of one to three words that may name a unit |
| `term` | a phrase documented knowledge defines as one unit |
| `dictionary` | the descriptions a source documents for its columns, with their coded values |
| `lease` | the freshness window of a concept |
| `principal` | the caller, a person or a service account |
| `credentials` | what a principal uses to reach data |
| `budget` | an amount that may be spent: the tokens a context may take, or the BigQuery bytes one principal may bill in one UTC day |
| `meter` | what counts the bytes each principal billed, by day, for the server's budget |
| `pack` | a domain's declarative rules |
| `document` | a source file such as a PDF |
| `fact` | one extracted, validated value |
| `question` | what is asked |
| `family` | a template that generates questions |
| `oracle` | where a gold answer comes from |
| `gold` | the correct answer |
| `arm` | one variant compared in evaluation |
| `corpus` | a folder of databases with past and held-out questions, for evaluation |
| `bridge` | the link from a business term to the columns that hold it |
| `decoy` | a column added to a copy of a database only to make retrieval harder |
| `hint` | a held-out question's note on what its phrases refer to or how a figure is computed |
| `novel` | said of a held-out question no past query is near |
| `literal` | what a question names exactly: a quoted phrase, a run of capitalized words, a date |
| `lookup` | the index of the values a source's text columns hold, read from the data dictionary and a sample of the source |
| `sample` | the distinct short values one text column holds, read once; a build records each table's samples in its concept so the server's lookup needs no source |
| `route` | the shortest join path that connects some tables |
| `memo` | a model's reply kept on disk, so a rerun asks the model nothing twice |
| `determinism` | the share of prompts a model, asked again, answers with the identical reply |
| `trial` | one question × arm × run |
| `judge` | the deterministic scorer of a trial |
| `verdict` | a judge's result |
| `mutation` | a deliberate defect for self-testing |
| `adversary` | an agent that attacks |
| `runner` | where trials execute |
| `harness` | a loop that drives steps: the evaluation orchestrator, or retrieval's own loop over its steps (`retrieval.harness`) |
| `note` | one concept as a reader is shown it, in one of its forms, with the columns its text covers |
| `brief` | a table's compact form: some or all of its columns, one short line each |
| `tally` | the weights retrieval's steps have found for one question, over columns, tables and concepts |
| `excerpt` | what one retrieval step shows an outside agent: compact text that states the tokens it takes |
| `speaker` | a model taking one turn of a conversation, offered tools it may call but never runs |
| `gate` | the deploy decision |
| `report` | the evaluation output |
| `release` | a deployed revision |
| `watcher` | the sync process |

**Verbs**

| Word | Meaning |
|---|---|
| `survey` | read a source's metadata |
| `draft` | write concept text |
| `verify` | record a human review |
| `publish` | write the bundle |
| `validate` | check against the OKF spec |
| `index` | build the search index |
| `search` | find concepts |
| `expand` | follow a concept's links to the concepts they reach |
| `gather` | assemble the notes one question needs, by running retrieval's steps |
| `fill` | spend a token budget on the notes that add the most weight per token |
| `answer` | respond to a question |
| `query` | run read-only SQL or a log filter |
| `trace` | follow a statement's columns back to their tables |
| `replay` | make a change to a copy of a database and compare what watch flags with what broke |
| `rename` | copy a database with every table and column named by a neutral token, rewriting what names it |
| `smoke` | ask a few held-out questions of the served product, end to end, to see that it works |
| `solve` | have a model write the SQL for a held-out question, then run it and compare its rows with the gold |
| `mine` | find the units past queries share, and the phrases that name them |
| `attest` | run a metric's attester |
| `locate` | find pages in a document |
| `extract` | pull values from pages |
| `normalize` | convert units, signs, periods |
| `check` | apply validation rules; for a query, compile it against its source without reading a row |
| `load` | write facts to BigQuery |
| `stage` | create trials |
| `rule` | judge a trial |
| `mutate` | apply a mutation |
| `admit` | pass the gate |
| `deploy` | ship a release |
| `reconcile` | compare sources with the bundle |
| `fingerprint` | compute a fingerprint |
| `sketch` | summarize the values each column of a table holds |
| `authorize` | decide access |
| `charge` | add the bytes a statement billed to its caller's day |
| `refuse` | decline to answer |

**Proper nouns** (allowed as single words): `bigquery`, `gemini`, `documentai`, `xbrl`, `okf`, `mcp`, `adk`, `sql`, `sqlite`, `pat`, `pbt`.

## 4. Banned words

These name nothing: `data`, `info`, `item`, `items`, `object`, `thing`, `stuff`, `manager`, `handler`, `helper`, `util`, `utils`, `misc`, `common`, `base`, `impl`, `process`, `do`, `perform`, `temp`, `tmp`, `foo`, `bar`.

## 5. Exemptions

1. **Python's own names:** `__init__`, `__all__`, `__eq__`, `__main__`, `self`, `cls`.
2. **The `test_` marker:** pytest requires the prefix; the rest is one word, grouped by a scenario class. For example `class Ungrounded:` with `def test_rejects(self)`.
3. **External names at the boundary:** keys and parameters defined by others keep their spelling, *only* in the code that talks to them. Examples:
   - OKF: `stale_after`, `okf_version`, `superseded_by`
   - ADK: `starting_prompt`, `conversation_plan`
   - BigQuery: `maximum_bytes_billed`
   - Google Cloud APIs

   They are translated into single-word names on entry and never passed further in.
4. **Prose documents** (`docs/*.md` bodies) are English; their **file names** are still one word.

## 6. Enforcement

| Option | Pattern |
|---|---|
| `module-rgx` | `^([a-z]+\|__init__\|__main__)$` |
| `class-rgx` | `^([A-Z][a-z]+\|[A-Z]{2,5})$` |
| `function-rgx` | `^([a-z]+\|test_[a-z]+)$` |
| `method-rgx` | `^([a-z]+\|test_[a-z]+\|__[a-z]+__)$` |
| `attr-rgx`, `argument-rgx`, `variable-rgx`, `inlinevar-rgx` | `^[a-z]+$` |
| `const-rgx` | `^([A-Z]+\|__[a-z]+__)$` |
| `class-attribute-rgx` | `^([A-Z]+\|[a-z]+)$` |
| `good-names` | `i,j,k,e,f,_` |
| `bad-names` | the §4 list |

Outside pylint:
- **YAML keys, columns, CLI commands, MCP tool names and file names** are checked by a small `tools/lint/names.py` check in CI, which applies the same pattern (`^[a-z]+$`) and the §4 list.
- **The story test:** a reviewer reads one module top to bottom aloud. Anything that doesn't read as prose is a review comment.

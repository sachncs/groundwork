# Retrieval

Retrieval is a harness: a set of steps, each of which reads one kind of evidence and reports what it found, and a loop that drives them. One question rarely names the concepts it needs. It names a value ("orders shipped to Lisbon"), a business phrase ("active customers"), or a measure whose table only a join reaches. A single top-k lookup over concept text finds what the question's words match and stops there. The steps instead follow what each finding points to: the column that holds a named value, the tables a definition reads, the join path between the tables found.

The same steps are driven two ways:

* **Inside**, by retrieval's own loop (`retrieval.harness`), which assembles the notes for a question deterministically, within a token budget.
* **Outside**, by an agent that calls the steps itself, one at a time, in its own order (`retrieval.steps`): a person's assistant over the server's MCP tools, or the solving model in the evaluation.

The server also serves the inside loop whole, as the `context` tool: one call runs the internal harness for a question and answers with its notes and the schema they reach (see [the served harness](#the-served-harness)), so an agent starts from what the loop gathers and drives the steps only to look further.

Neither uses a model to retrieve, and neither uses a vector store.

## The steps

| Step | Reads | Finds |
|---|---|---|
| terms | The question | Its words, its literals (quoted text, runs of capitalised words, dates) and its numbers (`retrieval.terms`). |
| search | The bundle | The concepts the words find, best first, and the columns whose names or dictionary words share them, weighed by how rare each word is among the columns. |
| concept | The bundle | One concept as a note, in one of its forms: a brief of a table's columns or of a definition, or its full body (`retrieval.notes`). |
| values | The data dictionary and a sample of the database | The columns that hold a value the question names, matched as folded text: the dictionary's listed values, and up to 2000 distinct short text values per column, read from the database once (`retrieval.lookup`). A column the database refuses, fails or runs out of time to read is skipped and recorded with the reason, and the step's record counts them. |
| expand | The bundle | The concepts one concept links to: the tables a definition reads, the tables a table joins, and its alternatives (`retrieval.graph`). |
| joins | The bundle | The shortest join path that connects some tables, through declared and proven joins and the join paths mined from past queries, with each join's key pair. |
| check | The database's planner | Whether a candidate query compiles, with the names it does not know. The query is prefixed with `EXPLAIN`, so no row is read (`retrieval.checker`). |
| fill | The candidates | The notes that cover the most weight per token within the budget (`retrieval.budget`). |

A note is a concept as a reader is shown it, with the columns its text covers. A column counts as covered only when the note's text shows it with what it means; a table, once any note speaks of it. A table may be shown as a brief of only the columns asked about, a brief of every column, or its full body; a definition as its title, description and SQL, or its full body, each with a line for every table it reads. Sizes are whitespace tokens, counted the same way everywhere.

## The internal harness

`Harness.gather(question, budget)` runs the steps in a fixed order over a shared tally of weights on columns, tables and concepts:

1. **terms** reads the question.
2. **search** lends each concept found the reciprocal of its rank, and the same to its tables and to the columns a definition's SQL names; each column whose words meet the question's is weighed by how well they do.
3. **values** weighs each column that holds a value the question names; a value several columns hold is shared among them.
4. **expand** follows the links of the best concepts, lending what it reaches half their weight, round after round (at most two) until a round adds nothing or the candidates already overfill the budget.
5. **joins** connects the best tables by their shortest path and weighs the tables it passes through and its key columns.
6. **fill** spends the budget greedily: at each turn it takes a new concept's smallest form, or grows a taken one, whichever adds the most uncovered weight per token, skipping a move that does not fit. Leftover tokens grow the notes taken to fuller forms.

The fill shows only the concepts the steps reached: a table no step reached is never shown, however much budget is left, so the loop is scored on what it found, as a ranked list is. Every step is recorded with what it was handed, what it found and the tokens its candidates would take. The same question always gathers the same notes.

`gather` also takes a view, the test of which concepts a caller may see. The steps still weigh every concept, as search scores words over the whole bundle, but only the concepts the view admits are ranked and filled: the budget goes to what the caller may read, and a hidden concept never shadows a visible alternative. The record of the steps before fill is not held to the view, so it is never shown to a caller. Where a hidden concept must not move even the order of what is shown, `Harness.narrowed` readies the same steps over the visible concepts alone: its search counts word rarity over them, its links, joins, columns and values are theirs, so it gathers exactly what a bundle holding only them would.

## The external harness

`retrieval.steps.Steps` hands the same steps to an agent one call at a time. Each call answers with an **excerpt**: compact text, one line per finding, whose last line states the tokens it takes, such as `[values: 12 tokens]`, so an agent that spends a budget can count what it reads. No excerpt holds more than 400 tokens, or the limit the caller passes; a longer one is cut at a line and says how many lines were left out.

### Over MCP

The server serves the steps as tools beside `search` and `concept`:

| Tool | Arguments | Answers with |
|---|---|---|
| `context` | `question`, `budget` | The internal harness's notes for the question, then the schema of the tables they reach; see [the served harness](#the-served-harness). |
| `expand` | `path` | A line for each concept the concept links to. |
| `values` | `text` | A line for each value the text names, with the column that lists it. |
| `joins` | `tables` | The path, each join's key pair, the tables no join reaches. |
| `check` | `source`, `statement` | `compiles`, or the engine's message and the names it does not know. |

The tools follow the server's access rules (see [security](security.md)). Each runs as its caller and shows only what the caller may see: a hidden concept is reported exactly as a missing one, no column or value of a table that any hidden concept binds is shown, a join path never passes through such a table, and naming one to `joins` reads exactly as naming a table that does not exist. They read the bundle, never a source: each table's columns are read back from its concept's Schema section, and the values `values` knows are those the data dictionary lists and those the build sampled into each table's concept (`x-groundwork-values`: up to 200 distinct short values of each non-sensitive text column, unless the source sets `samples: false`), indexed only for the columns the concept lists and does not mark sensitive. `check` alone reaches a source, a SQLite one, which it asks to `EXPLAIN` the statement with the caller's credentials; a source that cannot compile a statement without running it is refused.

### The served harness

`context` is the tool a client calls first, with the question in plain words. It runs `Harness.gather` for the question (`Steps.context`) and answers with one excerpt:

1. the notes gathered, in the order the fill took them, the same notes the `harness` arm is scored on;
2. then the schema of the tables those notes reach (`retrieval.outline`): one compact `CREATE TABLE` line per table, with the columns the notes cover, its primary key, and a foreign key for each join the graph knows between the tables shown. The graph keeps no direction for a join, so each is written once, on the side whose column refers to the other's key.

The notes and the schema share one budget of whitespace tokens, 4000 unless the caller asks for another between 500 and 8000 (a request outside that range is held to its nearer end); the excerpt's closing line counts within it. They are fitted by `outline.fit`, the same code that fits every arm under `--schema found` in the evaluation (see [evaluation](evaluation.md)): the notes are filled at the whole budget, refilled smaller by what the pair ran over until they fit, and the limits between are then halved to keep the largest fill that fits.

What the caller may not see is left out before any step runs, not after the fill: the caller's view is narrowed so that it also hides any concept that speaks of a table the caller may not see (a definition that reads a hidden table is hidden with it), and the harness runs over the concepts that view admits alone (`Steps.harnessed`, built once for each set of visible concepts and reused, the 32 most recent kept). The budget is therefore spent on visible notes alone, and nothing hidden weighs on which notes are taken or in what order. `search` runs over the harness narrowed to the concepts the caller sees. A caller who sees everything is served the bundle's own harness, the one the evaluation scores. A table enters the schema only when a visible note reaches it, so the schema holds no hidden table, and no join to one. Nothing marks what was left out: no count, no placeholder, no message.

#### Using it from a client

For a question to be answered with one query, the pattern that measured best is the simplest: call `context` with the question and write the query from what it returns. In a measured run with a capable model, answering from `context` in one step was right more often than an agent loop over the same tools, and telling the loop to answer from `context` and run `query` only to check a value did not close that gap: running queries mid-task tended to pull the answer away from what the context showed. The other tools are for when the context lacks something the question needs: `values` for an unfamiliar literal, `joins` for a table the notes do not connect, `concept` for a definition's full text.

### In the evaluation

The `agent` arm of `groundwork solve` hands the same steps to the solving model as function tools: `search`, `concept`, `expand`, `values`, `joins` and `check`. The model calls them in its own order and ends with its query. The loop runs every call, charges every answer to the budget, skips a call past the step cap or the budget, and records each call in the trial's trace (see [the agent arm](evaluation.md#the-agent-arm)).

## How the evaluation compares them

Every arm is held to the same rules:

* **One budget.** Every arm's notes share one budget of whitespace tokens, filled the same way, and the agent arm's tool answers are charged against the same number.
* **One bundle per history condition.** The `bridge`, `harness` and `agent` arms read exactly the bundle the bridge arm builds from the past questions of each condition: none, all, or all but those near the question (ablated). The `table` arm reads the bundle of one concept per table.
* **No held-out leak.** Nothing derived from a held-out question's SQL or hint reaches any step. A build refuses any record that is not history; value lookups read only the database itself. Tests reveal every held-out question first, as a run does, then show that their marker, SQL and hints reach nothing the `harness` or `agent` arm gathers or is shown under ablation, and that the marker does reach them when it is deliberately handed to a build as history.

Two commands measure them:

| Command | Model | Arms | Measures |
|---|---|---|---|
| `groundwork bridge` | None | `table`, `bridge`, `harness` | Whether retrieval finds the columns each held-out question's gold reads: recall at 5 and within 1000 and 2000 tokens. |
| `groundwork solve` | `models.agent` | `table`, `bridge`, `harness`, `evidence`, `bare`, and `agent` when asked for | Whether the query the model then writes returns the gold rows. |

The reports pair the arms question by question: each history-reading arm against `table` and `bare`, `harness` against `bridge`, and `agent` against `harness` and `bridge` under the same condition, each with its count, effect, 95% interval and minimum detectable effect. The internal harness is compared without a model, so the gain from the loop itself is read apart from what a model does with it; the external harness can only be compared by execution accuracy, since what it reads depends on the model.

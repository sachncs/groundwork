# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Scoring: how much of a question's gold the retrieved concepts cover.

The scorer is the only reader of held-out SQL and evidence: held
reveals them, and nothing on the build path calls it. Each sound
held-out question is then scored against what retrieval returns for
its words from one shelf.

A concept covers columns. A definition covers the columns its
recorded lineage reads; a table's concept covers every column of
its table; any other concept covers none. A table counts as covered,
"<table>.*", once any of its columns is.

* Link recall at k is the share of the gold columns the first k
  concepts cover together, for k of 1, 5 and 10.
* Exact cover is whether the first five cover every gold column.
* Budget recall is the same share for the notes a reader is shown
  within a budget of whitespace tokens: 1000 and 2000 tokens unless
  others are asked for, the same for every arm, so an arm cannot win
  by returning more or larger concepts. Under the "found" schema
  (see outline) the schema the notes reach shares that budget, and
  counts as covering what it shows: the notes and the schema are
  fitted together, the notes' budget cut by what the pair ran over
  until they fit. Every arm fills the budget the same way (see
  retrieval.budget): the notes that cover the most weight per token,
  each concept weighed by its rank, a table shown as a brief of its
  columns when its body does not fit. No arm pads its budget with
  tables its retrieval did not reach. A note covers what its text
  shows: a table's columns, or the columns a definition's SQL
  names. The gold columns covered and the tokens taken are kept for
  each budget, so two arms can be compared column by column.
* Evidence recovery asks whether the first five recover what the
  question's evidence (its hint) names, as hint reads it over the
  gold SQL's tables. When it states a formula, a definition among
  them must compute one of its normalised predicates, derived
  expressions or the comparisons inside them; when it names only
  columns, the five must cover all of them together. Evidence that
  names nothing is "unscored", with hint's reason, never guessed and
  never dropped silently.
* Bridge recall is link recall at five over the columns of the gold
  mappings the question names, when it names any.

The harness arm retrieves from the bridge arm's own shelf, by
retrieval's loop of steps rather than one search: its ranked
concepts, those its steps reached, are scored like any arm's, and
the notes it gathers within each budget are scored as the budget
recall. It sees the question's words and nothing else.

For example:

    >>> from groundwork.evaluation.bridge import scoring
    >>> scoring.recall(frozenset({"t.a", "t.b"}), frozenset({"t.a"}))
    0.5
"""

import dataclasses
from collections.abc import Iterable, Mapping, Sequence

from groundwork.bundle import definition
from groundwork.core import errors
from groundwork.core import lineage
from groundwork.core import values
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import gold
from groundwork.evaluation.bridge import hint
from groundwork.evaluation.bridge import outline
from groundwork.evaluation.bridge import shelves
from groundwork.retrieval import budget as budgets
from groundwork.retrieval import graph
from groundwork.retrieval import harness as harnesses
from groundwork.retrieval import notes
from groundwork.retrieval import terms

TOPS = (1, 5, 10)
BUDGETS = (1000, 2000)
COVER = 5
DEPTH = 50
STEP = 16
HIT = "hit"
MISS = "miss"
UNSCORED = "unscored"
NONE = "none"


@dataclasses.dataclass(frozen=True, slots=True)
class Score:
    """How well one shelf's retrieval covers one question's gold.

    Attributes:
        recall: Link recall at each of TOPS.
        cover: True when the first COVER concepts cover every gold
            column.
        budget: The recall of the context shown within each
            budget, in the order the budgets were asked for.
        evidence: "hit" or "miss" when the evidence names a formula
            or a column, "unscored" when it names neither, and
            "none" when the question has no evidence.
        bridged: Link recall at COVER over the gold mappings'
            columns, or None when the question names no mapping.
        retrieved: The concept IDs retrieved, best first, up to the
            largest of TOPS.
        reason: Why the evidence is unscored, as hint gives it; ""
            otherwise.
        covered: The gold columns the context covers within each
            budget, sorted.
        spent: The whitespace tokens the context takes within each
            budget: the notes', and the schema's under "found".
    """

    recall: tuple[float, ...]
    cover: bool
    budget: tuple[float, ...]
    evidence: str = NONE
    bridged: float | None = None
    retrieved: tuple[str, ...] = ()
    reason: str = ""
    covered: tuple[tuple[str, ...], ...] = ()
    spent: tuple[int, ...] = ()


def held(source: corpus.Corpus, database: str) -> tuple[corpus.Record, ...]:
    """Reveals one database's held-out questions, SQL and evidence.

    It is the only reader of held-out SQL and evidence, and only the
    scorer calls it.

    Args:
        source: The corpus.
        database: The database's name.

    Returns:
        The held-out questions, in file order, revealed.

    Raises:
        groundwork.core.errors.Invalid: The questions file is
            malformed.
    """
    found = []
    for where, entry in corpus.lines(source.root / corpus.QUESTIONS):
        record = corpus.record(entry, where, reveal=True)
        if record.database == database and record.split == corpus.TEST:
            found.append(record)
    return tuple(found)


def covers(
    concept: values.Concept, catalog: Mapping[str, Sequence[str]]
) -> frozenset[str]:
    """Lists the columns a concept covers.

    Args:
        concept: The concept.
        catalog: The column names of each table, by its name.

    Returns:
        A definition's recorded columns, or every column of a bound
        table, each also as "<table>.*"; nothing for other concepts.
    """
    recorded = definition.recorded(concept)
    if recorded is not None:
        columns: Iterable[str] = recorded.columns
        tables: Iterable[str] = recorded.tables
    elif concept.binding is not None and concept.binding.name in catalog:
        name = concept.binding.name
        columns = [f"{name}.{column}" for column in catalog[name]]
        tables = [name]
    else:
        return frozenset()
    return frozenset(columns) | frozenset(
        f"{table}.{gold.EVERY}" for table in tables
    )


def union(found: Iterable[notes.Note]) -> frozenset[str]:
    """Lists the columns some notes cover together.

    Args:
        found: The notes.

    Returns:
        Every column and table any of them covers.
    """
    return frozenset().union(*(note.covers for note in found))


def recall(wanted: frozenset[str], covered: frozenset[str]) -> float:
    """Measures the share of wanted columns that are covered.

    Args:
        wanted: The gold columns; never empty for a sound question.
        covered: The columns the retrieved concepts cover.

    Returns:
        The covered share, from zero to one; one when nothing is
        wanted.
    """
    if not wanted:
        return 1.0
    return len(wanted & covered) / len(wanted)


def packed(
    ranked: Sequence[values.Concept],
    shelf: shelves.Shelf,
    budget: int,
    text: str = "",
) -> list[notes.Note]:
    """Fills a token budget with notes on ranked concepts.

    Only the best of a set of alternatives is shown (see
    graph.leaders). Each table among them may also be shown as a
    brief of only the columns the question names, as named finds
    them, so a table too wide for the budget still shows what was
    asked about.

    Args:
        ranked: The retrieved concepts, best first.
        shelf: The shelf they came from.
        budget: The most whitespace tokens the notes may take.
        text: The question; empty for no brief of named columns.

    Returns:
        The notes taken, as retrieval.budget fills them, each
        concept weighed by the reciprocal of its rank.
    """
    ranked = graph.leaders(ranked)
    scribe = notes.Scribe(shelf.assets)
    focus = named(text, ranked, shelf)
    forms = [scribe.forms(concept, focus) for concept in ranked]
    weights = budgets.weigh(forms)
    return budgets.fill(
        [note for listed in forms for note in listed], weights, budget
    )


def named(
    text: str, ranked: Sequence[values.Concept], shelf: shelves.Shelf
) -> frozenset[str]:
    """Lists the columns of the ranked tables a question names.

    A column is named when a word of its name, read as
    retrieval.terms reads words, is a word of the question. This is
    plain matching by name, with no weighing, so any arm can use it.

    Args:
        text: The question.
        ranked: The retrieved concepts.
        shelf: The shelf they came from.

    Returns:
        The named columns, as "<table>.<column>".
    """
    asked = set(terms.words(text))
    tables = {asset.name: asset for asset in shelf.assets}
    found = set()
    for concept in ranked:
        binding = concept.binding
        if not asked or binding is None or binding.name not in tables:
            continue
        for column in tables[binding.name].columns:
            if asked & set(terms.words(column.name)):
                found.add(f"{binding.name}.{column.name}")
    return frozenset(found)


def computes(concept: values.Concept, shelf: shelves.Shelf) -> frozenset[str]:
    """Lists what a definition's computation derives or filters.

    Args:
        concept: Any concept.
        shelf: The shelf it is on.

    Returns:
        Its computation's normalised derived expressions and
        predicates; nothing when it has none that traces.
    """
    sql = definition.statement(concept, definition.COMPUTATION, shelf.root)
    if sql is None:
        return frozenset()
    spoken = definition.dialect(concept, shelf.dialect)
    try:
        found = lineage.trace(sql, shelf.catalog, spoken)
    except errors.Invalid:
        return frozenset()
    return hint.formulas(found, spoken)


def recover(
    settled: gold.Gold,
    retrieved: Sequence[values.Concept],
    shelf: shelves.Shelf,
) -> tuple[str, str]:
    """Asks whether the retrieved concepts recover the evidence.

    Args:
        settled: The sound question.
        retrieved: The first COVER concepts retrieved.
        shelf: The shelf they came from.

    Returns:
        "hit", "miss", "unscored" or "none", as Score describes,
        with the reason when it is unscored.
    """
    if not settled.record.evidence.strip():
        return NONE, ""
    read = hint.Reader(settled.found, shelf.catalog, shelf.dialect).read(
        settled.record.evidence
    )
    if read.reason:
        return UNSCORED, read.reason
    if read.marks:
        recovered = any(
            computes(concept, shelf) & read.marks for concept in retrieved
        )
    else:
        covered = frozenset().union(
            *(covers(concept, shelf.catalog) for concept in retrieved)
        )
        recovered = read.columns <= covered
    return (HIT if recovered else MISS), ""


def loop(shelf: shelves.Shelf) -> harnesses.Harness:
    """Reads a shelf's loop of retrieval steps.

    Args:
        shelf: The shelf.

    Returns:
        Its harness.

    Raises:
        groundwork.core.errors.Invalid: The shelf was built without
            one.
    """
    if shelf.harness is None:
        raise errors.Invalid(f"the shelf at {shelf.root} has no harness")
    return shelf.harness


def rank(
    text: str,
    shelf: shelves.Shelf,
    arm: str = shelves.BRIDGE,
    budget: int = max(BUDGETS),
) -> list[values.Concept]:
    """Retrieves concepts for a question's words.

    Args:
        text: The question.
        shelf: The shelf to search.
        arm: The arm; the harness arm ranks by its loop of steps,
            every other by search.
        budget: The budget the harness arm's loop runs at, the
            largest of those scored.

    Returns:
        Up to DEPTH concepts, best first.
    """
    if arm == shelves.HARNESS:
        gathered = loop(shelf).gather(text, budget)
        return [shelf.concepts[path] for path in gathered.ranked[:DEPTH]]
    return [
        shelf.concepts[hit.path]
        for hit in shelf.search.find(text, limit=DEPTH)
    ]


def show(
    text: str,
    shelf: shelves.Shelf,
    arm: str,
    budget: int,
    ranked: Sequence[values.Concept] | None = None,
) -> list[notes.Note]:
    """Gathers the notes one arm shows a reader within a budget.

    Args:
        text: The question.
        shelf: The shelf to retrieve from.
        arm: The arm; the harness arm gathers by its loop of steps,
            every other fills the budget from its ranked concepts.
        budget: The most whitespace tokens the notes may take.
        ranked: The arm's ranked concepts, when already retrieved.

    Returns:
        The notes, in the order they were taken.
    """
    if arm == shelves.HARNESS:
        return list(loop(shelf).gather(text, budget).notes)
    if ranked is None:
        ranked = rank(text, shelf, arm)
    return packed(ranked, shelf, budget, text)


def framed(
    text: str,
    shelf: shelves.Shelf,
    arm: str,
    budget: int,
    ranked: Sequence[values.Concept] | None = None,
) -> tuple[list[notes.Note], str]:
    """Fits an arm's notes and the schema they reach into one budget.

    The notes are filled first at the whole budget; while they and
    the schema they reach together run over it, the notes are filled
    again at a budget smaller by what was run over. Since a smaller
    fill can drop more than it had to, the limits between the one
    that fits and the last that ran over are then halved down to
    within STEP tokens, keeping the largest that fits. Every arm is
    fitted this way.

    Args:
        text: The question.
        shelf: The shelf to retrieve from.
        arm: The arm.
        budget: The most whitespace tokens the notes and the schema
            may take together.
        ranked: The arm's ranked concepts, when already retrieved.

    Returns:
        The notes, in the order they were taken, and the schema they
        reach, as outline draws it; nothing when no notes fit.
    """
    if ranked is None and arm != shelves.HARNESS:
        ranked = rank(text, shelf, arm)

    def fit(limit: int) -> tuple[list[notes.Note], str, int]:
        """Fills the notes at one limit and draws their schema.

        Args:
            limit: The budget the notes are filled at.

        Returns:
            The notes, their schema, and how far both together run
            over the whole budget.
        """
        taken = show(text, shelf, arm, limit, ranked)
        drawn = outline.drawn(shelf.assets, union(taken))
        spent = sum(note.size for note in taken) + outline.size(drawn)
        return taken, drawn, spent - budget

    limit, above = budget, budget + 1
    while True:
        if limit <= 0:
            return [], ""
        taken, drawn, over = fit(limit)
        if over <= 0:
            break
        above, limit = limit, limit - over
    while above - limit > STEP:
        middle = (limit + above) // 2
        tried, reached, over = fit(middle)
        if over <= 0:
            taken, drawn, limit = tried, reached, middle
        else:
            above = middle
    return taken, drawn


def measure(
    text: str,
    shelf: shelves.Shelf,
    arm: str,
    budget: int,
    schema: str,
    ranked: Sequence[values.Concept],
) -> tuple[frozenset[str], int]:
    """Measures what an arm's context covers within one budget.

    Args:
        text: The question.
        shelf: The shelf to retrieve from.
        arm: The arm.
        budget: The budget.
        schema: "full" or "found", as outline describes them.
        ranked: The arm's ranked concepts.

    Returns:
        What the notes cover, and under "found" what the schema they
        reach shows; and the tokens they take together.
    """
    if schema == outline.FOUND:
        taken, drawn = framed(text, shelf, arm, budget, ranked)
        shown = outline.sighted(shelf.assets, union(taken))
        spent = sum(note.size for note in taken) + outline.size(drawn)
        return union(taken) | outline.covers(shown), spent
    taken = show(text, shelf, arm, budget, ranked)
    return union(taken), sum(note.size for note in taken)


def score(
    settled: gold.Gold,
    shelf: shelves.Shelf,
    arm: str = shelves.BRIDGE,
    limits: Sequence[int] = BUDGETS,
    schema: str = outline.FULL,
) -> Score:
    """Scores one sound question against one shelf's retrieval.

    Only the question's words reach retrieval; its SQL and evidence
    are read here, after, to score what came back.

    Args:
        settled: The sound question.
        shelf: The shelf to retrieve from.
        arm: The arm, which decides how the shelf is retrieved from.
        limits: The token budgets the context is scored within.
        schema: "full" or "found": whether the schema the notes
            reach shares each budget, as outline describes.

    Returns:
        The score.
    """
    question = settled.record.question
    ranked = rank(question, shelf, arm, max(limits))
    wanted = gold.wanted(settled.found)
    shown = [
        measure(question, shelf, arm, limit, schema, ranked)
        for limit in limits
    ]

    def within(concepts: Iterable[values.Concept]) -> float:
        """Measures the recall of some retrieved concepts.

        Args:
            concepts: The concepts.

        Returns:
            Their link recall.
        """
        covered: frozenset[str] = frozenset()
        for concept in concepts:
            covered |= covers(concept, shelf.catalog)
        return recall(wanted, covered)

    first = ranked[:COVER]
    bridged = None
    if settled.bridges:
        mapped = frozenset(
            column for link in settled.bridges for column in link.columns
        )
        covered = frozenset().union(
            *(covers(concept, shelf.catalog) for concept in first)
        )
        bridged = recall(mapped, covered)
    evidence, reason = recover(settled, first, shelf)
    return Score(
        recall=tuple(within(ranked[:top]) for top in TOPS),
        cover=within(first) == 1.0,
        budget=tuple(recall(wanted, reached) for reached, _ in shown),
        evidence=evidence,
        bridged=bridged,
        retrieved=tuple(concept.path for concept in ranked[: max(TOPS)]),
        reason=reason,
        covered=tuple(tuple(sorted(wanted & reached)) for reached, _ in shown),
        spent=tuple(spent for _, spent in shown),
    )

# Copyright 2026 The Groundwork Authors. All rights reserved.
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
* Budget recall is the same share for the concepts that fit in a
  budget of whitespace tokens of concept text, taken in rank order
  until the next would not fit: 1000 and 2000 tokens, the same for
  every arm, so an arm cannot win by returning more or larger
  concepts.
* Evidence recovery asks whether a definition among the first five
  computes what the question's evidence states. The evidence's
  formulas are traced over the gold SQL's tables and normalised like
  any expression or predicate; evidence with no formula that traces
  is "unscored", never guessed and never dropped silently.
* Bridge recall is link recall at five over the columns of the gold
  mappings the question names, when it names any.

For example:

    >>> from groundwork.evaluation.bridge import scoring
    >>> scoring.recall(frozenset({"t.a", "t.b"}), frozenset({"t.a"}))
    0.5
    >>> scoring.pieces("active refers to status = 1")
    ['active refers to status = 1', 'status = 1', 'active']
"""

import dataclasses
import re
from collections.abc import Iterable, Mapping, Sequence

from groundwork.bundle import definition
from groundwork.bundle import okf
from groundwork.core import errors
from groundwork.core import lineage
from groundwork.core import values
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import gold
from groundwork.evaluation.bridge import novelty
from groundwork.evaluation.bridge import shelves
from groundwork.sources import sqlite

TOPS = (1, 5, 10)
BUDGETS = (1000, 2000)
COVER = 5
DEPTH = 50
HIT = "hit"
MISS = "miss"
UNSCORED = "unscored"
NONE = "none"
CLAUSES = re.compile(r";|\n|\.\s|,\s+(?=[a-z][\w ]*\s(?:refers?|means?)\s)")
STATES = re.compile(
    r"\s+(?:refers?\s+to|means?|stands?\s+for|is\s+defined\s+as"
    r"|denotes|indicates)\s+",
    re.IGNORECASE,
)
EQUALS = re.compile(r"\s*=\s*")


@dataclasses.dataclass(frozen=True, slots=True)
class Score:
    """How well one shelf's retrieval covers one question's gold.

    Attributes:
        recall: Link recall at each of TOPS.
        cover: True when the first COVER concepts cover every gold
            column.
        budget: Link recall within each of BUDGETS.
        evidence: "hit" or "miss" when the evidence states a formula
            that traces, "unscored" when it states none that does,
            and "none" when the question has no evidence.
        bridged: Link recall at COVER over the gold mappings'
            columns, or None when the question names no mapping.
        retrieved: The concept IDs retrieved, best first, up to the
            largest of TOPS.
    """

    recall: tuple[float, ...]
    cover: bool
    budget: tuple[float, ...]
    evidence: str = NONE
    bridged: float | None = None
    retrieved: tuple[str, ...] = ()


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


def size(concept: values.Concept) -> int:
    """Counts the whitespace tokens of a concept's file text.

    Args:
        concept: The concept.

    Returns:
        The number of whitespace-separated tokens in its file.
    """
    return len(okf.encode(concept).split())


def fit(ranked: Sequence[values.Concept], budget: int) -> list[values.Concept]:
    """Takes concepts in rank order while they fit in a token budget.

    Args:
        ranked: The retrieved concepts, best first.
        budget: The most whitespace tokens of concept text.

    Returns:
        The leading concepts whose text fits together; it stops at
        the first that would not fit, so no smaller concept further
        down can be picked over a better one.
    """
    taken = []
    spent = 0
    for concept in ranked:
        spent += size(concept)
        if spent > budget:
            break
        taken.append(concept)
    return taken


def pieces(clause: str) -> list[str]:
    """Lists the texts in one clause of evidence that may be formulas.

    Args:
        clause: One clause, such as "active refers to status = 1".

    Returns:
        The whole clause, then what follows and what precedes the
        first stating word such as "refers to" or "means", or else
        the first equals sign.
    """
    text = clause.strip()
    found = [text]
    for pattern in (STATES, EQUALS):
        parts = pattern.split(text, maxsplit=1)
        if len(parts) == 2:
            found += [parts[1].strip(), parts[0].strip()]
            break
    return [piece for piece in found if piece]


def formula(
    piece: str,
    tables: Sequence[str],
    catalog: Mapping[str, Sequence[str]],
    dialect: str,
) -> frozenset[str]:
    """Traces one text as a predicate, else as an expression.

    The text is read over all the tables together first, then over
    each table alone, as a predicate and then as an output.

    Args:
        piece: The text.
        tables: The gold SQL's tables.
        catalog: The column names of each table, by its name.
        dialect: The SQL dialect.

    Returns:
        Its normalised derived expressions and predicates; nothing
        when it does not trace or derives nothing.
    """
    groups = [tuple(tables)]
    if len(tables) > 1:
        groups += [(table,) for table in tables]
    for group in groups:
        named = ", ".join(sqlite.quote(name) for name in group)
        for sql in (
            f"SELECT 1 FROM {named} WHERE {piece}",
            f"SELECT {piece} FROM {named}",
        ):
            try:
                found = lineage.trace(sql, catalog, dialect)
            except errors.Invalid:
                continue
            return novelty.signature(found, dialect)
    return frozenset()


def stated(
    evidence: str,
    tables: Sequence[str],
    catalog: Mapping[str, Sequence[str]],
    dialect: str,
) -> frozenset[str]:
    """Traces the formulas evidence states.

    Args:
        evidence: The question's evidence.
        tables: The gold SQL's tables.
        catalog: The column names of each table, by its name.
        dialect: The SQL dialect.

    Returns:
        The normalised derived expressions and predicates of every
        clause's first piece that traces to one.
    """
    found: set[str] = set()
    for clause in CLAUSES.split(evidence):
        for piece in pieces(clause):
            marks = formula(piece, tables, catalog, dialect)
            if marks:
                found |= marks
                break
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
    return novelty.signature(found, spoken)


def recover(
    settled: gold.Gold,
    retrieved: Sequence[values.Concept],
    shelf: shelves.Shelf,
) -> str:
    """Asks whether a retrieved definition computes the evidence.

    Args:
        settled: The sound question.
        retrieved: The first COVER concepts retrieved.
        shelf: The shelf they came from.

    Returns:
        "hit", "miss", "unscored" or "none", as Score describes.
    """
    if not settled.record.evidence.strip():
        return NONE
    marks = stated(
        settled.record.evidence,
        settled.found.tables,
        shelf.catalog,
        shelf.dialect,
    )
    if not marks:
        return UNSCORED
    for concept in retrieved:
        if computes(concept, shelf) & marks:
            return HIT
    return MISS


def rank(text: str, shelf: shelves.Shelf) -> list[values.Concept]:
    """Retrieves concepts for a question's words.

    Args:
        text: The question.
        shelf: The shelf to search.

    Returns:
        Up to DEPTH concepts, best first.
    """
    return [
        shelf.concepts[hit.path]
        for hit in shelf.search.find(text, limit=DEPTH)
    ]


def score(settled: gold.Gold, shelf: shelves.Shelf) -> Score:
    """Scores one sound question against one shelf's retrieval.

    Args:
        settled: The sound question.
        shelf: The shelf to retrieve from.

    Returns:
        The score.
    """
    ranked = rank(settled.record.question, shelf)
    wanted = gold.wanted(settled.found)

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
    return Score(
        recall=tuple(within(ranked[:top]) for top in TOPS),
        cover=within(first) == 1.0,
        budget=tuple(within(fit(ranked, limit)) for limit in BUDGETS),
        evidence=recover(settled, first, shelf),
        bridged=bridged,
        retrieved=tuple(concept.path for concept in ranked[: max(TOPS)]),
    )

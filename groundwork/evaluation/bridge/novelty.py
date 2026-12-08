# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Novelty: how much of a held-out question its history already holds.

A definition mined from a past query that is a near copy of a
held-out question can win by reuse alone, which says little about
questions nobody asked before. So every held-out question is
compared with each past query of its database in three ways: the
Jaccard overlap of the columns their lineages read, whether they
share a normalised derived expression or filter predicate, and the
Jaccard overlap of the words of the two questions.

A past query is near a question when it shares an expression or a
predicate with it, or its columns overlap by at least one half. A
question is novel when no past query is near it, and near otherwise.
The words never decide; they are reported so a reader can see how
alike the questions sound.

An expression or predicate is normalised before comparing: casts and
parentheses are dropped, the two sides of an equality are put in
order, and the text is lowercased. A predicate that only equates two
columns is a join, not a filter, and an output that is a bare column
derives nothing, so neither counts.

For example:

    >>> from groundwork.evaluation.bridge import novelty
    >>> novelty.normalize("CAST(1 = orders.state AS INTEGER)", "sqlite")
    'orders.state = 1'
    >>> novelty.jaccard(frozenset("ab"), frozenset("bc"))
    0.3333333333333333
"""

import dataclasses
import re
from collections.abc import Iterable, Mapping, Sequence

from sqlglot import exp

from groundwork.core import errors
from groundwork.core import lineage
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import gold

THRESHOLD = 0.5
WORD = re.compile(r"[a-z0-9]+")


@dataclasses.dataclass(frozen=True, slots=True)
class Past:
    """One past query, reduced to what novelty compares.

    Attributes:
        name: The past question's id.
        columns: The columns its SQL reads, as gold.wanted lists
            them.
        signature: Its normalised derived expressions and filter
            predicates.
        words: The words of its question.
    """

    name: str
    columns: frozenset[str]
    signature: frozenset[str]
    words: frozenset[str]


@dataclasses.dataclass(frozen=True, slots=True)
class Overlap:
    """How much of one held-out question its history holds.

    Attributes:
        columns: The largest column Jaccard against any past query.
        shared: True when a past query shares a normalised derived
            expression or filter predicate with it.
        words: The largest word Jaccard against any past question.
        near: The ids of the past queries near it, in history order.
    """

    columns: float = 0.0
    shared: bool = False
    words: float = 0.0
    near: tuple[str, ...] = ()

    def novel(self) -> bool:
        """Reports whether no past query is near the question.

        Returns:
            True when the question is novel.
        """
        return not self.near


def node(text: str, dialect: str) -> exp.Expr | None:
    """Parses one expression or predicate a lineage wrote.

    Args:
        text: The expression.
        dialect: The SQL dialect it is written in.

    Returns:
        Its syntax tree, or None when it does not parse.
    """
    query = gold.tree(text, dialect)
    if not isinstance(query, exp.Select) or len(query.expressions) != 1:
        return None
    (first,) = query.expressions
    assert isinstance(first, exp.Expr)
    return first


def tidy(part: exp.Expr) -> exp.Expr:
    """Drops one cast or parenthesis, or orders an equality's sides.

    Args:
        part: One node of an expression.

    Returns:
        The node to keep in its place.
    """
    if isinstance(part, (exp.Cast, exp.Paren)) and isinstance(
        part.this, exp.Expr
    ):
        return part.this
    if isinstance(part, (exp.EQ, exp.NEQ)):
        left, right = part.this, part.expression
        if order(left) > order(right):
            return type(part)(this=right, expression=left)
    return part


def order(side: exp.Expr) -> tuple[bool, str]:
    """Sorts one side of an equality: columns first, then by text.

    Args:
        side: One side.

    Returns:
        Its sort key.
    """
    return (side.find(exp.Column) is None, side.sql())


def normalize(text: str, dialect: str) -> str:
    """Writes an expression or predicate in one canonical spelling.

    Args:
        text: The expression.
        dialect: The SQL dialect it is written in.

    Returns:
        Its canonical text; its lowercased words with single spaces
        when it does not parse.
    """
    parsed = node(text, dialect)
    if parsed is None:
        return " ".join(text.lower().split())
    written = parsed.sql(dialect=dialect)
    while True:
        # A replaced node is not visited again in the same pass, so
        # passes repeat until nothing changes.
        parsed = parsed.transform(tidy)
        previous, written = written, parsed.sql(dialect=dialect)
        if written == previous:
            return written.lower()


def signature(found: lineage.Lineage, dialect: str) -> frozenset[str]:
    """Lists the derived expressions and predicates of a statement.

    Args:
        found: The statement's lineage.
        dialect: The SQL dialect it is written in.

    Returns:
        Its filter predicates, except those that only equate two
        columns, and its outputs that compute something from a
        column, each normalised.
    """
    kept = []
    for text in found.filters:
        parsed = node(text, dialect)
        if (
            isinstance(parsed, exp.EQ)
            and isinstance(parsed.this, exp.Column)
            and isinstance(parsed.expression, exp.Column)
        ):
            continue
        kept.append(normalize(text, dialect))
    for text in found.outputs:
        parsed = node(text, dialect)
        if (
            parsed is None
            or isinstance(parsed, exp.Column)
            or not parsed.find(exp.Column)
        ):
            continue
        kept.append(normalize(text, dialect))
    return frozenset(kept)


def words(text: str) -> frozenset[str]:
    """Lists the words of a question.

    Args:
        text: The question.

    Returns:
        Its lowercase runs of letters and digits.
    """
    return frozenset(WORD.findall(text.lower()))


def jaccard(first: frozenset[str], second: frozenset[str]) -> float:
    """Measures how much two sets overlap.

    Args:
        first: One set.
        second: The other.

    Returns:
        The size of their intersection over the size of their union;
        zero when both are empty.
    """
    union = first | second
    return len(first & second) / len(union) if union else 0.0


def trace(
    records: Iterable[corpus.Record],
    catalog: Mapping[str, Sequence[str]],
    dialect: str,
) -> tuple[Past, ...]:
    """Reduces past queries to what novelty compares.

    Args:
        records: The past questions, with their SQL.
        catalog: The column names of each table, by its name.
        dialect: The SQL dialect the SQL is written in.

    Returns:
        One Past per question whose SQL traces, in order; SQL that
        does not trace can be near nothing and is left out.
    """
    found = []
    for record in records:
        try:
            traced = lineage.trace(record.sql, catalog, dialect)
        except errors.Invalid:
            continue
        found.append(
            Past(
                name=record.name,
                columns=gold.wanted(traced),
                signature=signature(traced, dialect),
                words=words(record.question),
            )
        )
    return tuple(found)


def measure(
    found: lineage.Lineage,
    question: str,
    pasts: Sequence[Past],
    dialect: str,
) -> Overlap:
    """Compares one held-out question with its database's history.

    Args:
        found: The lineage of the question's gold SQL.
        question: The question's words.
        pasts: The past queries.
        dialect: The SQL dialect of the gold SQL.

    Returns:
        The overlap, naming every past query near the question.
    """
    columns = gold.wanted(found)
    marks = signature(found, dialect)
    asked = words(question)
    best = Overlap()
    near = []
    for past in pasts:
        overlap = jaccard(columns, past.columns)
        shared = bool(marks & past.signature)
        if shared or overlap >= THRESHOLD:
            near.append(past.name)
        best = Overlap(
            columns=max(best.columns, overlap),
            shared=best.shared or shared,
            words=max(best.words, jaccard(asked, past.words)),
        )
    return dataclasses.replace(best, near=tuple(near))

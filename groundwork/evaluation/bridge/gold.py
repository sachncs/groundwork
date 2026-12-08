# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Gold: what a held-out question's SQL reads, and whether it is sound.

A held-out question's gold is the lineage of its SQL: the columns it
reads, by the part each plays. The SQL is run first, read-only, and a
question whose SQL fails, returns no rows or cannot be traced is
noisy: it is reported in a bucket of its own, with the reason, and
never counted in the scores, so a broken gold neither helps nor hurts
an arm. A sound question's result is kept as a digest of its rows, so
a later change can tell whether the answer moved.

Each sound question also gets a shape, from the parts of its SQL: a
single column, an expression, a filter, a join, an aggregate, or
several of these at once ("multi"); and the gold mappings whose
concept its words name.

For example:

    >>> from groundwork.core import lineage
    >>> from groundwork.evaluation.bridge import gold
    >>> found = lineage.trace(
    ...     "SELECT name FROM customers WHERE status = 1",
    ...     {"customers": ["id", "name", "status"]}, "sqlite")
    >>> gold.shape(found)
    'filter'
    >>> sorted(gold.wanted(found))
    ['customers.name', 'customers.status']
"""

import dataclasses
import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence

from sqlglot import exp

from groundwork.core import errors
from groundwork.core import lineage
from groundwork.core import values
from groundwork.evaluation.bridge import corpus
from groundwork.sources import sqlite

ROWS = 10_000_000
LIMITS = values.Limits(rows=ROWS)
SHAPES = ("single", "expression", "filter", "join", "aggregate", "multi")
NOISES = ("error", "empty", "untraced")
EVERY = "*"
ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Case, exp.If)


@dataclasses.dataclass(frozen=True, slots=True)
class Gold:
    """A held-out question with what its gold SQL reads and returns.

    Attributes:
        record: The question, revealed: its SQL and evidence kept.
        found: The lineage of its SQL; empty when it is noisy.
        noise: Why the question is noisy: "error" when its SQL
            fails, "empty" when it returns no rows, "untraced" when
            its lineage cannot be traced or reads no table; "" when
            it is sound.
        detail: The error behind the noise, for people.
        shape: The shape of its SQL, one of SHAPES; "" when noisy.
        digest: A digest of its result rows as a multiset; "" when
            its SQL fails.
        bridges: The gold mappings whose concept its words name.
    """

    record: corpus.Record
    found: lineage.Lineage = lineage.Lineage()
    noise: str = ""
    detail: str = ""
    shape: str = ""
    digest: str = ""
    bridges: tuple[corpus.Bridge, ...] = ()


def mark(rows: Iterable[Sequence[object]]) -> str:
    """Digests result rows as a multiset, ignoring their order.

    Args:
        rows: The rows.

    Returns:
        The hexadecimal SHA-256 of the sorted rows' text.
    """
    hasher = hashlib.sha256()
    for line in sorted(repr(tuple(row)) for row in rows):
        hasher.update(line.encode("utf-8"))
        hasher.update(b"\n")
    return hasher.hexdigest()


def run(source: sqlite.Sqlite, sql: str) -> tuple[int, str]:
    """Runs one statement read-only and digests its result.

    Args:
        source: The database.
        sql: One statement.

    Returns:
        The number of rows and the digest of the rows.

    Raises:
        groundwork.core.errors.Error: The statement failed.
    """
    receipt = source.query(sql, None, LIMITS)
    return len(receipt.rows), mark(receipt.rows)


def tree(text: str, dialect: str) -> exp.Expr | None:
    """Parses one output expression.

    Args:
        text: The expression, as a lineage writes it.
        dialect: The SQL dialect it is written in.

    Returns:
        The expression's syntax tree, or None when it does not parse.
    """
    try:
        return lineage.parse(f"SELECT {text}", dialect)
    except errors.Invalid:
        return None


def expressive(node: exp.Expr) -> bool:
    """Reports whether an output computes more than an aggregate.

    Args:
        node: The output's syntax tree.

    Returns:
        True when it holds arithmetic, a CASE or IF, or a function
        that is not an aggregate.
    """
    return any(
        isinstance(part, ARITHMETIC)
        or (isinstance(part, exp.Func) and not isinstance(part, exp.AggFunc))
        for part in node.walk()
    )


def shape(found: lineage.Lineage, dialect: str = sqlite.DIALECT) -> str:
    """Names the shape of a statement from its lineage.

    Args:
        found: The statement's lineage.
        dialect: The SQL dialect its outputs are written in.

    Returns:
        "join" when it reads several tables, "filter" when it has
        filter predicates, "aggregate" when it aggregates or groups,
        "expression" when an output computes something; "multi" when
        more than one of these holds, and "single" when none does.
    """
    trees = [tree(text, dialect) for text in found.outputs]
    outputs = [node for node in trees if node is not None]
    parts = [
        name
        for name, present in (
            ("join", len(found.tables) > 1),
            ("filter", bool(found.filters)),
            (
                "aggregate",
                bool(found.aggregated or found.grouped)
                or any(node.find(exp.AggFunc) for node in outputs),
            ),
            ("expression", any(expressive(node) for node in outputs)),
        )
        if present
    ]
    if len(parts) > 1:
        return "multi"
    return parts[0] if parts else "single"


def wanted(found: lineage.Lineage) -> frozenset[str]:
    """Lists what a retrieval must cover to cover a statement.

    Args:
        found: The statement's lineage.

    Returns:
        Its qualified columns; for a statement that reads no column,
        such as a bare row count, each table it reads as
        "<table>.*".
    """
    if found.columns:
        return frozenset(found.columns)
    return frozenset(f"{table}.{EVERY}" for table in found.tables)


def named(
    question: str, bridges: Sequence[corpus.Bridge]
) -> tuple[corpus.Bridge, ...]:
    """Finds the gold mappings whose concept a question's words name.

    Args:
        question: The question's words.
        bridges: The database's gold mappings.

    Returns:
        Each mapping whose concept appears in the question as whole
        words, in any case.
    """
    text = question.lower()
    return tuple(
        link
        for link in bridges
        if re.search(
            r"(?<![a-z0-9])"
            + re.escape(link.concept.lower())
            + r"(?![a-z0-9])",
            text,
        )
    )


def settle(
    record: corpus.Record,
    source: sqlite.Sqlite,
    catalog: Mapping[str, Sequence[str]],
    bridges: Sequence[corpus.Bridge] = (),
) -> Gold:
    """Runs and traces one held-out question's gold SQL.

    Args:
        record: The revealed question.
        source: Its database.
        catalog: The column names of each table, by its name.
        bridges: The database's gold mappings.

    Returns:
        The gold: sound with its lineage, shape and result digest,
        or noisy with the reason.

    Raises:
        groundwork.core.errors.Invalid: The question was not
            revealed, so it has no SQL.
    """
    if not record.sql:
        raise errors.Invalid(f"question {record.name} is not revealed")
    try:
        count, digest = run(source, record.sql)
    except errors.Error as failure:
        return Gold(record, noise="error", detail=str(failure))
    if not count:
        return Gold(record, noise="empty", digest=digest)
    try:
        found = lineage.trace(record.sql, catalog, source.dialect)
    except errors.Invalid as failure:
        return Gold(
            record, noise="untraced", detail=str(failure), digest=digest
        )
    if not wanted(found):
        return Gold(
            record, noise="untraced", detail="reads no table", digest=digest
        )
    return Gold(
        record,
        found=found,
        shape=shape(found, source.dialect),
        digest=digest,
        bridges=named(record.question, bridges),
    )

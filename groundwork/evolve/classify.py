# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Classify: naming why a development trial failed, without a model.

Each failure falls into exactly one class, tested in a fixed order:

* coverage: the gold reads a source that is not configured;
* agent: the agent errored or timed out, so there is no answer;
* retrieval: search never returned a gold table;
* ranking: search returned every gold table, but one was not used;
* join: the right tables were used with a different join;
* metric: the right tables and join, but a wrong computation, such as
  the aggregate, a filter or the arithmetic.

Joins are compared by the columns they equate, ignoring table names
and aliases, so "o.customer = c.id" matches "customers.id =
orders.customer".

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evolve import classify
    >>> question = values.Question(
    ...     name="q", text="?", family="f", judge="number",
    ...     gold=values.Gold(kind="number", value=1))
    >>> verdict = values.Verdict(values.Trial(question, "full"),
    ...                          "number", False)
    >>> truth = classify.Truth(tables=("sales/orders",))
    >>> classify.classify(verdict, values.Answer("2"), truth,
    ...                   retrieved=(), used=()).value
    'retrieval'
"""

import dataclasses
import enum
import re
from collections.abc import Collection

from groundwork.core import errors
from groundwork.core import values

JOIN = re.compile(
    r"\bON\b(?P<on>.*?)(?=\bJOIN\b|\bWHERE\b|\bGROUP\b|\bORDER\b|\bLIMIT\b"
    r"|\bHAVING\b|\bQUALIFY\b|\bUNION\b|\bWINDOW\b|\)|;|$)"
    r"|\bUSING\s*\((?P<using>[^)]*)\)",
    re.IGNORECASE | re.DOTALL,
)
EQUALS = re.compile(r"([\w.`\"]+)\s*=\s*([\w.`\"]+)")

Pair = tuple[str, str]


class Class(enum.Enum):
    """Why a failed trial failed.

    Attributes:
        RETRIEVAL: Search never returned a gold table.
        RANKING: Search returned the gold tables but one went unused.
        JOIN: The right tables were joined the wrong way.
        METRIC: The right tables and join, but a wrong computation.
        COVERAGE: The gold needs a source that is not configured.
        AGENT: The agent errored or timed out.
    """

    RETRIEVAL = "retrieval"
    RANKING = "ranking"
    JOIN = "join"
    METRIC = "metric"
    COVERAGE = "coverage"
    AGENT = "agent"


@dataclasses.dataclass(frozen=True, slots=True)
class Truth:
    """What the gold answer rests on.

    Attributes:
        tables: The concept paths of the tables the gold reads.
        joins: The gold's join conditions, such as
            "orders.customer = customers.id".
        sources: The source names the gold reads.
    """

    tables: tuple[str, ...]
    joins: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()


def column(name: str) -> str:
    """Reduces a qualified column reference to the column's name.

    Args:
        name: A reference such as "o.customer" or "`a.b`.id".

    Returns:
        The lowercase name after the last dot, without quotes.
    """
    return name.replace("`", "").replace('"', "").rsplit(".", 1)[-1].lower()


def pairs(text: str) -> frozenset[Pair]:
    """Reads the column pairs a set of equality conditions equates.

    Args:
        text: Conditions such as "a.x = b.y AND a.z = b.w".

    Returns:
        Each pair of column names, sorted within the pair.
    """
    found: set[Pair] = set()
    for left, right in EQUALS.findall(text):
        one, two = sorted((column(left), column(right)))
        found.add((one, two))
    return frozenset(found)


def joins(statement: str) -> frozenset[Pair]:
    """Reads the column pairs every join of a statement equates.

    ON conditions give their equalities; USING (a, b) equates each
    listed column with itself.

    Args:
        statement: The SQL.

    Returns:
        The joined column pairs.
    """
    found: set[Pair] = set()
    for match in JOIN.finditer(statement):
        if match.group("using") is not None:
            for name in match.group("using").split(","):
                if name.strip():
                    found.add((column(name.strip()), column(name.strip())))
        else:
            found |= pairs(match.group("on"))
    return frozenset(found)


def final(answer: values.Answer) -> str:
    """Finds the statement an answer's result came from.

    Args:
        answer: The answer.

    Returns:
        Its statement, or else its last receipt's, or else "".
    """
    if answer.statement:
        return answer.statement
    return answer.receipts[-1].statement if answer.receipts else ""


def classify(
    verdict: values.Verdict,
    answer: values.Answer | None,
    truth: Truth,
    retrieved: Collection[str],
    used: Collection[str],
    sources: Collection[str] | None = None,
) -> Class:
    """Names the one class a failed trial falls into.

    Args:
        verdict: The failing verdict.
        answer: The answer the arm gave, or None when the agent
            errored or timed out.
        truth: The tables, joins and sources the gold rests on.
        retrieved: The concept paths search returned in the trial.
        used: The concept paths the agent read or queried.
        sources: The configured source names, or None to skip the
            coverage check.

    Returns:
        The class.

    Raises:
        groundwork.core.errors.Invalid: The verdict passed.
    """
    if verdict.passed:
        raise errors.Invalid(f"{verdict.trial.question.name} passed")
    if sources is not None and any(
        source not in sources for source in truth.sources
    ):
        return Class.COVERAGE
    if answer is None:
        return Class.AGENT
    if any(table not in retrieved for table in truth.tables):
        return Class.RETRIEVAL
    if any(table not in used for table in truth.tables):
        return Class.RANKING
    expected = frozenset(pair for join in truth.joins for pair in pairs(join))
    if joins(final(answer)) != expected:
        return Class.JOIN
    return Class.METRIC

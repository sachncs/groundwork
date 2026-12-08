# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
r"""Execution: run a model's SQL and rule whether it returns the gold.

A model's answer to a held-out question is one SQLite query. The
query is taken from the reply, run read-only on the question's
database with a deadline, and its rows are compared with the rows
the gold SQL returns:

* as a multiset, so row order does not count, unless the gold SQL
  sorts its result at the top level with ORDER BY, when the order
  must match too;
* cell by cell, a number equal to another within a relative
  tolerance of one in a million, whether it is an integer or a
  float, and any other value exactly.

The outcome is "correct", "wrong" when the query ran and returned
other rows, "error" when there was no query or it failed, and
"timeout" when it ran past the deadline. Errors and timeouts count
as wrong answers, and are tallied apart so a report can say why.

For example:

    >>> from groundwork.evaluation.bridge import execution
    >>> execution.match([(1, "a"), (2.0, "b")], [(2, "b"), (1, "a")],
    ...                 sort=False)
    True
    >>> execution.ordered("SELECT a FROM t ORDER BY a")
    True
    >>> execution.extract("```sql\nSELECT 1;\n```")
    'SELECT 1'
"""

import dataclasses
import math
import pathlib
import re
import time
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import lineage
from groundwork.core import values
from groundwork.sources import sqlite

CORRECT = "correct"
WRONG = "wrong"
ERROR = "error"
TIMEOUT = "timeout"
OUTCOMES = (CORRECT, WRONG, ERROR, TIMEOUT)
TOLERANCE = 1e-6
DEADLINE = 30.0
DIGITS = 5
ROWS = 10_000_000
LIMITS = values.Limits(rows=ROWS)
FENCE = re.compile(r"```[A-Za-z]*\s*(.*?)```", re.DOTALL)

Rows = Sequence[Sequence[object]]


@dataclasses.dataclass(frozen=True, slots=True)
class Attempt:
    """One query a model wrote, run and ruled on.

    Attributes:
        sql: The query taken from the reply; empty when there was
            none.
        outcome: "correct", "wrong", "error" or "timeout".
        detail: Why it failed, for people; empty when it ran.
    """

    sql: str
    outcome: str
    detail: str = ""


def extract(reply: str) -> str:
    """Takes the query out of a model's reply.

    Args:
        reply: The reply, the query alone or inside a Markdown code
            fence.

    Returns:
        The first fenced block's text, or else the whole reply,
        trimmed of space and trailing semicolons.
    """
    found = FENCE.search(reply)
    text = found.group(1) if found is not None else reply
    return text.strip().rstrip(";").strip()


def ordered(sql: str) -> bool:
    """Reports whether a query sorts its result at the top level.

    Args:
        sql: The gold query.

    Returns:
        True when the outermost query, or the set operation that
        is outermost, has ORDER BY; False when it has none or does
        not parse.
    """
    try:
        tree = lineage.parse(sql, sqlite.DIALECT)
    except errors.Invalid:
        return False
    return tree.args.get("order") is not None


def numeric(cell: object) -> bool:
    """Reports whether a cell is a number, not a truth value.

    Args:
        cell: One value of a row.

    Returns:
        True for an int or float that is not a bool.
    """
    return isinstance(cell, (int, float)) and not isinstance(cell, bool)


def equal(left: object, right: object) -> bool:
    """Rules whether two cells hold the same value.

    Args:
        left: A cell of the gold rows.
        right: The cell in the same place of the model's rows.

    Returns:
        True for numbers within the relative tolerance, and for any
        other values that are equal.
    """
    if numeric(left) and numeric(right):
        first, second = float(left), float(right)  # type: ignore[arg-type]
        return first == second or math.isclose(
            first, second, rel_tol=TOLERANCE
        )
    return left == right


def rank(cell: object) -> tuple[int, object]:
    """Gives the sort key of one cell, the same for close numbers.

    Args:
        cell: One value of a row.

    Returns:
        A kind and a value: numbers rounded to DIGITS significant
        digits, so numbers within the tolerance sort together.
    """
    if cell is None:
        return (0, 0)
    if numeric(cell):
        return (1, float(f"{float(cell):.{DIGITS}g}"))  # type: ignore[arg-type]
    if isinstance(cell, str):
        return (2, cell)
    return (3, repr(cell))


def match(gold: Rows, rows: Rows, sort: bool) -> bool:
    """Rules whether a model's rows are the gold rows.

    Args:
        gold: The rows the gold query returned.
        rows: The rows the model's query returned.
        sort: True when the order must match as well.

    Returns:
        True when there are as many rows, each as wide, and every
        cell matches its pair, after sorting both when order does
        not count.
    """
    if len(gold) != len(rows):
        return False
    first, second = list(gold), list(rows)
    if not sort:
        first.sort(key=lambda row: [rank(cell) for cell in row])
        second.sort(key=lambda row: [rank(cell) for cell in row])
    for one, two in zip(first, second):
        if len(one) != len(two):
            return False
        if not all(equal(left, right) for left, right in zip(one, two)):
            return False
    return True


def execute(
    file: pathlib.Path, sql: str, deadline: float = DEADLINE
) -> tuple[tuple[object, ...], ...]:
    """Runs one query read-only, with a deadline.

    Args:
        file: The database file.
        sql: One query.
        deadline: The most seconds it may run.

    Returns:
        Its rows.

    Raises:
        groundwork.core.errors.Error: The query was refused, failed
            or ran past the deadline.
    """
    source = sqlite.Sqlite(file.stem, file, deadline)
    return source.query(sql, None, LIMITS).rows


def attempt(
    file: pathlib.Path,
    reply: str,
    gold: Rows,
    sort: bool,
    deadline: float = DEADLINE,
) -> Attempt:
    """Runs a model's reply as a query and rules on its rows.

    Args:
        file: The database file.
        reply: The model's reply.
        gold: The rows the gold query returned.
        sort: True when the gold query orders its result, so the
            order must match.
        deadline: The most seconds the query may run.

    Returns:
        The attempt: correct or wrong when the query ran, an error
        when there was none or it failed, and a timeout when it ran
        past the deadline.
    """
    sql = extract(reply)
    if not sql:
        return Attempt(sql, ERROR, "the reply holds no query")
    start = time.monotonic()
    try:
        rows = execute(file, sql, deadline)
    except errors.Error as failure:
        late = time.monotonic() - start >= deadline
        return Attempt(sql, TIMEOUT if late else ERROR, str(failure))
    return Attempt(sql, CORRECT if match(gold, rows, sort) else WRONG)

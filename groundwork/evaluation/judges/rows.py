# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Rows: the judge of exact query results.

The answer's result set must equal the gold rows. Row order is ignored
unless the gold is marked ordered, column order is ignored, and
numbers agree within the gold tolerance. The module also holds the
cell comparison and the choice of an answer's final receipt, which the
other result judges share.

The gold value is either a list of rows, or a mapping with "rows", and
optionally "columns" (names, so answer columns are matched by name)
and "ordered" (true when the question sorts its result).

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.judges import rows
    >>> gold = values.Gold(kind="rows", value=[["north", 10]])
    >>> question = values.Question(
    ...     name="q", text="Sales by region", family="math",
    ...     judge="rows", gold=gold)
    >>> trial = values.Trial(question=question, arm="full")
    >>> receipt = values.Receipt(
    ...     source="warehouse", statement="SELECT ...",
    ...     columns=("total", "region"), rows=((10.0, "north"),))
    >>> answer = values.Answer(text="North sold 10.", receipts=(receipt,))
    >>> rows.Rows().rule(trial, answer).passed
    True
"""

import dataclasses
import decimal
import math
from collections.abc import Mapping, Sequence

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.judges import attestation

Row = tuple[object, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Table:
    """The gold result set a rows question expects.

    Attributes:
        rows: The expected rows.
        columns: The expected column names, or empty when unnamed.
        ordered: True when row order matters.
    """

    rows: tuple[Row, ...]
    columns: tuple[str, ...] = ()
    ordered: bool = False


def numeric(value: object) -> bool:
    """Reports whether a cell holds a number rather than a flag or text.

    Args:
        value: A result cell.

    Returns:
        True for ints, floats and decimals, but not booleans.
    """
    return isinstance(value, (int, float, decimal.Decimal)) and not (
        isinstance(value, bool)
    )


def agree(left: object, right: object, tolerance: float) -> bool:
    """Reports whether two result cells hold the same value.

    Numbers agree within the absolute tolerance, or a relative 1e-9
    for floating point noise. Other values agree when equal or when
    their text forms are equal, so a date matches its ISO string. A
    flag never agrees with anything but a flag.

    Args:
        left: One cell.
        right: The other cell.
        tolerance: The allowed absolute difference between numbers.

    Returns:
        True when the cells agree.
    """
    if numeric(left) and numeric(right):
        return math.isclose(
            float(left),  # type: ignore[arg-type]
            float(right),  # type: ignore[arg-type]
            rel_tol=1e-9,
            abs_tol=tolerance,
        )
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    return left == right or str(left).strip() == str(right).strip()


def final(answer: values.Answer) -> values.Receipt | None:
    """Chooses the receipt that holds the answer's result.

    That is the last receipt of the answer's final statement, or else
    the last data receipt. Attester receipts are never results.

    Args:
        answer: The answer to read.

    Returns:
        The result receipt, or None when the answer made no data call.
    """
    receipts = [
        receipt
        for receipt in answer.receipts
        if receipt.source != attestation.SOURCE
    ]
    for receipt in reversed(receipts):
        if receipt.statement == answer.statement:
            return receipt
    return receipts[-1] if receipts else None


def row(value: object) -> Row:
    """Reads one gold row, treating a lone scalar as a one-cell row.

    Args:
        value: A row as written in the gold.

    Returns:
        The row as a tuple.
    """
    if isinstance(value, Sequence) and not isinstance(value, str):
        return tuple(value)
    return (value,)


def table(gold: values.Gold) -> Table:
    """Reads the expected result set from a gold value.

    Args:
        gold: The question's gold.

    Returns:
        The expected table.

    Raises:
        groundwork.core.errors.Invalid: The gold holds no rows.
    """
    value = gold.value
    columns: tuple[str, ...] = ()
    ordered = False
    if isinstance(value, Mapping):
        columns = tuple(str(name) for name in value.get("columns", ()))
        ordered = bool(value.get("ordered", False))
        value = value.get("rows")
    if not isinstance(value, Sequence) or isinstance(value, str):
        raise errors.Invalid(f"rows gold must list rows, not {value!r}")
    return Table(tuple(row(entry) for entry in value), columns, ordered)


def key(value: object) -> tuple[int, float, str]:
    """Gives a cell a sort key that orders mixed types stably.

    Args:
        value: A result cell.

    Returns:
        Numbers first by value, then everything else by text.
    """
    if numeric(value):
        return (0, float(value), "")  # type: ignore[arg-type]
    return (1, 0.0, str(value).strip())


def align(
    receipt: values.Receipt, expected: Table
) -> tuple[tuple[Row, ...], Table]:
    """Lays out answer and gold rows so column order cannot matter.

    When the gold names its columns and the receipt has all of them,
    the answer's columns are picked by name in gold order. Otherwise
    the cells of every answer row and every gold row are sorted.

    Args:
        receipt: The answer's result receipt.
        expected: The gold table.

    Returns:
        The answer's rows and the gold table, comparable cell by cell.
    """
    names = [name.casefold() for name in receipt.columns]
    wanted = [name.casefold() for name in expected.columns]
    if wanted and all(name in names for name in wanted):
        places = [names.index(name) for name in wanted]
        found = tuple(
            tuple(entry[place] for place in places) for entry in receipt.rows
        )
        return found, expected
    found = tuple(tuple(sorted(entry, key=key)) for entry in receipt.rows)
    gold = tuple(tuple(sorted(entry, key=key)) for entry in expected.rows)
    return found, dataclasses.replace(expected, rows=gold)


def matches(left: Row, right: Row, tolerance: float) -> bool:
    """Reports whether two rows agree cell by cell.

    Args:
        left: One row.
        right: The other row.
        tolerance: The allowed absolute difference between numbers.

    Returns:
        True when the rows have the same width and every cell agrees.
    """
    return len(left) == len(right) and all(
        agree(one, other, tolerance) for one, other in zip(left, right)
    )


def missing(
    found: Sequence[Row], expected: Table, tolerance: float
) -> int | None:
    """Finds the first gold row the answer lacks.

    Args:
        found: The answer's rows, laid out like the gold.
        expected: The gold table, laid out like the answer.
        tolerance: The allowed absolute difference between numbers.

    Returns:
        The place of the first unmatched gold row, or None when all
        are matched.
    """
    if expected.ordered:
        for place, (gold, answer) in enumerate(zip(expected.rows, found)):
            if not matches(gold, answer, tolerance):
                return place
        return None
    unused = list(found)
    for place, gold in enumerate(expected.rows):
        for spot, answer in enumerate(unused):
            if matches(gold, answer, tolerance):
                del unused[spot]
                break
        else:
            return place
    return None


class Rows:
    """Rules on questions whose gold is an exact result set.

    Attributes:
        name: The judge's name, as questions refer to it.
    """

    name = "rows"

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Rules whether the answer's result set equals the gold rows.

        Args:
            trial: The trial being judged.
            answer: What the system under test returned.

        Returns:
            The verdict, naming the first missing row when it fails.

        Raises:
            groundwork.core.errors.Invalid: The gold holds no rows.
        """
        gold = trial.question.gold
        written = table(gold)
        receipt = final(answer)
        if receipt is None:
            reason = "the answer has no result rows"
        else:
            found, expected = align(receipt, written)
            count = len(expected.rows)
            if len(found) != count:
                reason = f"expected {count} rows, got {len(found)}"
            else:
                place = missing(found, expected, gold.tolerance)
                reason = (
                    ""
                    if place is None
                    else f"missing row {written.rows[place]}"
                )
        return values.Verdict(
            trial=trial,
            judge=self.name,
            passed=not reason,
            reason=reason or "the rows match",
            answer=answer,
        )

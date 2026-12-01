# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Grounding: numbers in an answer come only from receipts.

The model never computes, recalls or rounds a figure on its own. It
picks the concept and the parameters; BigQuery does the arithmetic,
and every number in the final answer must match a value in a receipt
from a data call made while answering. The server publishes this
rule to clients, and check() applies it to an answer's text.

A stated number matches a receipt value when it equals that value
rounded to the decimals stated, so "1,234.6" matches 1234.5678. A
number stated with a percent sign also matches a receipt fraction,
so "12.5%" matches 0.125. Digits glued to letters, such as the year
in "FY2025", are labels, not numbers.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.server import grounding
    >>> receipt = values.Receipt(source="warehouse", statement="SELECT",
    ...                          rows=((1234.5678, 0.125),))
    >>> grounding.check("PAT was 1,234.6, up 12.5%.", [receipt]).passed
    True
    >>> grounding.check("PAT was 1,300.", [receipt]).unmatched
    (1300.0,)
"""

import dataclasses
import re
from collections.abc import Iterable

from groundwork.core import values

RULE = """\
Grounding rule: every number in an answer must come from a receipt.

1. Call concept before using data on that concept.
2. Compute nothing yourself. Totals, ratios, differences, rankings
   and set operations are done in SQL by the query tool or by a
   certified metric through the metric tool.
3. State each number exactly as a receipt row gives it, or rounded
   to fewer decimals. A percentage may restate a receipt fraction.
4. When no visible concept covers the question, answer that it is
   not available from these sources. Abstaining is a correct answer.
5. A metric result is attested only when the metric tool reports
   attested as true; never call a value attested otherwise.
"""

EPSILON = 1e-9
PATTERN = re.compile(
    r"""
    (?<![\w.])
    (?P<open>\(\s*)?
    (?P<sign>[-−+])?\s*
    [$€£¥₹]?\s*
    (?P<digits>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)
    (?![\w])
    (?P<percent>\s*%)?
    (?P<close>\s*\))?
    """,
    re.VERBOSE,
)


@dataclasses.dataclass(frozen=True, slots=True)
class Statement:
    """One number as an answer states it.

    Attributes:
        value: The number.
        places: How many decimals were written.
        percent: True when a percent sign followed it.
    """

    value: float
    places: int
    percent: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class Result:
    """The outcome of the grounding check on one answer.

    Attributes:
        passed: True when every stated number matched a receipt.
        stated: Every number the answer states, in order.
        unmatched: The stated numbers no receipt holds.
    """

    passed: bool
    stated: tuple[float, ...]
    unmatched: tuple[float, ...]


def read(text: str) -> tuple[Statement, ...]:
    """Reads every number an answer states, as a person would.

    Commas are dropped, a figure in parentheses is negative as in
    accounts, and currency symbols are ignored.

    Args:
        text: The answer text.

    Returns:
        The stated numbers, in order.
    """
    found = []
    for match in PATTERN.finditer(text):
        digits = match.group("digits").replace(",", "")
        value = float(digits)
        negative = match.group("sign") in ("-", "−")
        if match.group("open") and match.group("close"):
            negative = not negative
        places = len(digits.partition(".")[2])
        found.append(
            Statement(
                value=-value if negative else value,
                places=places,
                percent=bool(match.group("percent")),
            )
        )
    return tuple(found)


def matches(statement: Statement, number: float) -> bool:
    """Reports whether a stated number restates a receipt value.

    Args:
        statement: The stated number.
        number: A value from a receipt.

    Returns:
        True when the value, rounded to the stated decimals, is the
        stated number; for a percentage, also when the value times
        100 is.
    """
    candidates = [number, number * 100] if statement.percent else [number]
    margin = 0.5 * 10 ** (-statement.places)
    return any(
        abs(candidate - statement.value) <= margin + EPSILON
        for candidate in candidates
    )


def check(text: str, receipts: Iterable[values.Receipt]) -> Result:
    """Applies the grounding rule to an answer.

    Args:
        text: The answer as worded for the user.
        receipts: Every receipt from the data calls made while
            answering.

    Returns:
        Whether every stated number came from a receipt, and which
        did not.
    """
    numbers = [number for receipt in receipts for number in receipt.numbers()]
    statements = read(text)
    unmatched = tuple(
        statement.value
        for statement in statements
        if not any(matches(statement, number) for number in numbers)
    )
    return Result(
        passed=not unmatched,
        stated=tuple(statement.value for statement in statements),
        unmatched=unmatched,
    )

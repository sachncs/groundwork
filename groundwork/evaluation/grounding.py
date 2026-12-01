# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Grounding: reading the numbers an answer states.

An answer may state numbers only when they came from a data call made
while answering. Before the grounding judge can compare, it has to
read the numbers out of worded text the way a person would: thousands
separators, Indian lakh grouping, accounting negatives in parentheses,
percent signs and currency symbols.

For example:

    >>> from groundwork.evaluation import grounding
    >>> grounding.numbers("Revenue was ₹1,23,456.5, a loss of ($12)")
    (123456.5, -12.0)
    >>> grounding.numbers("Margin fell to 12.5% from -3")
    (12.5, -3.0)
"""

import re

PATTERN = re.compile(
    r"""
    (?<![\w.])
    (?P<open>\(\s*)?
    (?P<sign>[-−+])?\s*
    [$€£¥₹]?\s*
    (?P<inner>[-−])?
    (?P<digits>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)
    (?P<exponent>[eE][-+]?\d+)?
    (?!\d)
    \s*%?
    (?P<close>\s*\))?
    """,
    re.VERBOSE,
)


def numbers(text: str) -> tuple[float, ...]:
    """Reads every number stated in worded text, in order.

    Commas are dropped, a figure wrapped in parentheses is negative as
    in accounts, and percent and currency symbols are ignored. Digits
    glued to letters, such as the year in "FY2025", are not numbers.

    Args:
        text: The answer text.

    Returns:
        The numbers as floats, in the order they appear.
    """
    found: list[float] = []
    for match in PATTERN.finditer(text):
        value = float(
            match.group("digits").replace(",", "")
            + (match.group("exponent") or "")
        )
        negative = match.group("sign") in ("-", "−") or bool(
            match.group("inner")
        )
        if match.group("open") and match.group("close"):
            negative = not negative
        found.append(-value if negative else value)
    return tuple(found)

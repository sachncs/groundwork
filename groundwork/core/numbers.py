# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Numbers: reading the figures that worded text states.

An answer may state numbers only when they came from a data call. To
check that, the server and the evaluation judges both read numbers
out of worded text the way a person would: thousands separators,
Indian lakh grouping, accounting negatives in parentheses, percent
signs and currency symbols. This module is the one reader they share.

Typical use:

    >>> from groundwork.core import numbers
    >>> numbers.read("Revenue was ₹1,23,456.5, a loss of ($12)")
    (123456.5, -12.0)
    >>> numbers.read("Margin fell to 12.5% from -3 in FY2025")
    (12.5, -3.0)
    >>> numbers.scan("12.50%")
    (Mention(value=12.5, places=2, percent=True),)
"""

import dataclasses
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
    (?P<percent>\s*%)?
    (?P<close>\s*\))?
    """,
    re.VERBOSE,
)


@dataclasses.dataclass(frozen=True, slots=True)
class Mention:
    """One number as text states it.

    Attributes:
        value: The number.
        places: How many decimals the text gives, after any exponent.
        percent: True when a percent sign follows it.
    """

    value: float
    places: int
    percent: bool = False


def scan(text: str) -> tuple[Mention, ...]:
    """Reads every number stated in text, with how it was written.

    Commas are dropped, a figure wrapped in parentheses is negative as
    in accounts, and currency symbols are ignored. Digits glued to
    letters, such as the year in "FY2025", are not numbers.

    Args:
        text: Worded text, such as an answer.

    Returns:
        The mentions, in the order they appear.
    """
    found = []
    for match in PATTERN.finditer(text):
        digits = match.group("digits").replace(",", "")
        exponent = match.group("exponent") or ""
        value = float(digits + exponent)
        negative = match.group("sign") in ("-", "−") or bool(
            match.group("inner")
        )
        if match.group("open") and match.group("close"):
            negative = not negative
        shift = int(exponent[1:]) if exponent else 0
        found.append(
            Mention(
                value=-value if negative else value,
                places=max(len(digits.partition(".")[2]) - shift, 0),
                percent=bool(match.group("percent")),
            )
        )
    return tuple(found)


def read(text: str) -> tuple[float, ...]:
    """Reads every number stated in text, in order.

    Args:
        text: Worded text, such as an answer.

    Returns:
        The numbers as floats, in the order they appear.
    """
    return tuple(mention.value for mention in scan(text))

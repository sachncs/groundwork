# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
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

from groundwork.core import numbers as reader


def numbers(text: str) -> tuple[float, ...]:
    """Reads every number stated in worded text, in order.

    Commas are dropped, a figure wrapped in parentheses is negative as
    in accounts, and percent and currency symbols are ignored. Digits
    glued to letters, such as the year in "FY2025", are not numbers.
    The reading is groundwork.core.numbers.read, shared with the
    server's grounding check.

    Args:
        text: The answer text.

    Returns:
        The numbers as floats, in the order they appear.
    """
    return reader.read(text)

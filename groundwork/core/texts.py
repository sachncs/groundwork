# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Texts: which columns hold text, and how long a short value is.

A value a question names, such as a city, is short text. The lookup
indexes such values, and the sources that sample them read only the
columns a survey declares as text, and only values short enough to
be named. This module is the one rule they share, so a column the
lookup would index is the column a source samples.

Typical use:

    >>> from groundwork.core import texts
    >>> from groundwork.core import values
    >>> texts.textual(values.Column("city", "VARCHAR(40)"))
    True
    >>> texts.textual(values.Column("amount", "REAL"))
    False
"""

from groundwork.core import values

# The words a declared type holds when the column holds text; the
# empty type, which SQLite allows, may hold text too.
TEXTS = ("char", "text", "clob", "string", "")
LONGEST = 60


def textual(column: values.Column) -> bool:
    """Reports whether a column may hold text values.

    Args:
        column: The column.

    Returns:
        True when its declared type names text, or it declares none.
    """
    kind = column.kind.lower()
    return any(word in kind for word in TEXTS[:-1]) or not kind

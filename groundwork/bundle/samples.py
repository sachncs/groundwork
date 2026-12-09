# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Samples: the short values a table's text columns hold, kept in it.

A build that samples a source records, in each table's concept, up to
LIMIT distinct short values of every text column under the
x-groundwork-values extension, so the file stays valid OKF. The
server reads them back into its value lookup, so a question that
names a value finds the column that holds it without reading the
source. Sensitive columns and restricted tables are never sampled,
and whoever can read the bundle can read these values. The recorded
mapping looks like this, one sorted list per column:

    x-groundwork-values:
      city: [Lisbon, Porto]
      status: [done, open]

Typical use:

    >>> from groundwork.bundle import samples
    >>> from groundwork.core import values
    >>> concept = values.Concept(
    ...     path="shop/customers", kind="SQLite Table",
    ...     extensions={samples.KEY: samples.record({"city": ("Porto",)})})
    >>> samples.recorded(concept)
    {'city': ['Porto']}
"""

from collections.abc import Mapping, Sequence

from groundwork.core import values

KEY = "x-groundwork-values"
LIMIT = 200


def record(found: Mapping[str, Sequence[str]]) -> dict[str, list[str]]:
    """Writes sampled values as the extension's mapping.

    Args:
        found: The values of each column sampled, by its name.

    Returns:
        Each column that holds any value, with its values as a list.
    """
    return {column: list(held) for column, held in found.items() if held}


def recorded(concept: values.Concept) -> dict[str, list[str]]:
    """Reads the values a concept records, by column.

    Args:
        concept: The concept.

    Returns:
        The text values of each column, by its name; empty when the
        concept records none. A malformed extension, a column that
        is not named by text or a list that is not a list are left
        out, as is every value that is not text.
    """
    listed = concept.extensions.get(KEY)
    if not isinstance(listed, Mapping):
        return {}
    found = {}
    for column, held in listed.items():
        if not isinstance(column, str) or not isinstance(held, (list, tuple)):
            continue
        kept = [value for value in held if isinstance(value, str)]
        if kept:
            found[column] = kept
    return found

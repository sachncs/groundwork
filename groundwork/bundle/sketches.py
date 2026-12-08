# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Sketches: what a table's concept remembers of its columns' values.

A build that sketches a source records, in each table's concept, a
summary of every column's values under the x-groundwork-sketches
extension, so the file stays valid OKF. Watch reads it back and
sketches the table again: a column whose name is unchanged but whose
values moved has been redefined. The recorded list looks like this,
one entry per column, with low and high only for numbers and codes
only for a column of few distinct values:

    x-groundwork-sketches:
    - column: status
      rows: 1200
      nulls: 0
      distinct: 2
      digest: 9f2c...
      codes:
      - [5feceb66ffc8, 800]
      - [6b86b273ff34, 400]

Typical use:

    >>> from groundwork.bundle import sketches
    >>> from groundwork.core import values
    >>> sketch = values.Sketch("status", 3, 0, 2, "ab", 0.0, 1.0,
    ...                        (("x", 2), ("y", 1)))
    >>> concept = values.Concept(
    ...     path="shop/customers", kind="BigQuery Table",
    ...     extensions={sketches.KEY: sketches.record([sketch])})
    >>> sketches.recorded(concept)["status"] == sketch
    True
"""

from collections.abc import Mapping, Sequence

from groundwork.core import values

KEY = "x-groundwork-sketches"
COUNTS = ("rows", "nulls", "distinct")
BOUNDS = ("low", "high")


def record(found: Sequence[values.Sketch]) -> list[dict[str, object]]:
    """Writes sketches as the extension's list of mappings.

    Args:
        found: The sketches, in column order.

    Returns:
        One mapping per sketch, leaving out bounds and codes it does
        not have.
    """
    listed: list[dict[str, object]] = []
    for sketch in found:
        entry: dict[str, object] = {
            "column": sketch.column,
            "rows": sketch.rows,
            "nulls": sketch.nulls,
            "distinct": sketch.distinct,
            "digest": sketch.digest,
        }
        if sketch.low is not None and sketch.high is not None:
            entry["low"], entry["high"] = sketch.low, sketch.high
        if sketch.codes:
            entry["codes"] = [[code, count] for code, count in sketch.codes]
        listed.append(entry)
    return listed


def whole(value: object) -> int | None:
    """Reads a recorded count.

    Args:
        value: What the file holds.

    Returns:
        The count, or None when it is not a whole number.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def number(value: object) -> float | None:
    """Reads a recorded bound.

    Args:
        value: What the file holds.

    Returns:
        The bound, or None when it is not a number.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def read(entry: object) -> values.Sketch | None:
    """Reads one recorded sketch.

    Args:
        entry: One item of the extension's list.

    Returns:
        The sketch, or None when the entry is not a mapping with a
        column, a digest and whole counts. Malformed bounds or codes
        are left out.
    """
    if not isinstance(entry, Mapping):
        return None
    column, digest = entry.get("column"), entry.get("digest")
    rows, nulls, distinct = (whole(entry.get(key)) for key in COUNTS)
    if not isinstance(column, str) or not isinstance(digest, str):
        return None
    if rows is None or nulls is None or distinct is None:
        return None
    low, high = (number(entry.get(key)) for key in BOUNDS)
    if low is None or high is None:
        low = high = None
    codes = []
    listed = entry.get("codes")
    for pair in listed if isinstance(listed, (list, tuple)) else ():
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            count = whole(pair[1])
            if count is not None:
                codes.append((str(pair[0]), count))
    return values.Sketch(
        column=column,
        rows=rows,
        nulls=nulls,
        distinct=distinct,
        digest=digest,
        low=low,
        high=high,
        codes=tuple(codes),
    )


def recorded(concept: values.Concept) -> dict[str, values.Sketch]:
    """Reads the sketches a concept records, by column.

    Args:
        concept: The concept.

    Returns:
        Each readable sketch, by its column's name; empty when the
        concept records none.
    """
    listed = concept.extensions.get(KEY)
    if not isinstance(listed, (list, tuple)):
        return {}
    found = {}
    for entry in listed:
        sketch = read(entry)
        if sketch is not None:
            found[sketch.column] = sketch
    return found

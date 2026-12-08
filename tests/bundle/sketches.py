# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: sketches recorded in a concept and read back."""

from groundwork.bundle import sketches
from groundwork.core import values

STATUS = values.Sketch("status", 3, 1, 2, "d1", codes=(("aa", 1), ("bb", 1)))
AMOUNT = values.Sketch("amount", 3, 0, 3, "d2", 4.0, 10.5)


def concept(listed: object) -> values.Concept:
    """Builds a table concept recording the given extension.

    Args:
        listed: What x-groundwork-sketches holds.

    Returns:
        The concept.
    """
    return values.Concept(
        path="shop/orders",
        kind="BigQuery Table",
        extensions={sketches.KEY: listed},
    )


def test_roundtrip() -> None:
    """What is recorded reads back the same, by column."""
    listed = sketches.record([STATUS, AMOUNT])
    assert "low" not in listed[0] and "codes" not in listed[1]
    assert sketches.recorded(concept(listed)) == {
        "status": STATUS,
        "amount": AMOUNT,
    }


def test_malformed() -> None:
    """Unreadable entries are skipped, and unreadable parts dropped."""
    listed = [
        "status",
        {"column": "a", "digest": "x", "rows": 1, "nulls": 0},
        {"column": "b", "digest": "x", "rows": True, "nulls": 0},
        {"column": 3, "digest": "x", "rows": 1, "nulls": 0, "distinct": 1},
        {
            "column": "c",
            "digest": "x",
            "rows": 2,
            "nulls": 0,
            "distinct": 2,
            "low": 1,
            "high": "9",
            "codes": [["aa", 1], ["bb", "1"], ["cc"], "dd"],
        },
    ]
    found = sketches.recorded(concept(listed))
    assert list(found) == ["c"]
    assert found["c"].low is None and found["c"].high is None
    assert found["c"].codes == (("aa", 1),)
    assert not sketches.recorded(concept({"status": {}}))
    assert not sketches.recorded(values.Concept(path="a", kind="b"))

# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: sampled values recorded in a concept and read back."""

from groundwork.bundle import samples
from groundwork.core import values


def concept(listed: object) -> values.Concept:
    """Builds a table concept that records some values.

    Args:
        listed: What x-groundwork-values holds.

    Returns:
        The concept.
    """
    return values.Concept(
        path="shop/customers",
        kind="SQLite Table",
        extensions={samples.KEY: listed},
    )


def test_roundtrip() -> None:
    """Recorded values read back as they were, empty columns gone."""
    listed = samples.record({"city": ("Lisbon", "Porto"), "kind": []})
    assert listed == {"city": ["Lisbon", "Porto"]}
    assert samples.recorded(concept(listed)) == listed


def test_malformed() -> None:
    """A malformed extension or entry is left out, never an error."""
    assert not samples.recorded(concept(["city"]))
    assert not samples.recorded(concept("city"))
    assert not samples.recorded(values.Concept(path="a", kind="b"))
    found = samples.recorded(
        concept(
            {
                "city": ["Lisbon", 7, None],
                "kind": "kiosk",
                3: ["x"],
                "code": [1, 2],
            }
        )
    )
    assert found == {"city": ["Lisbon"]}

# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: metamorphic relations catch answers that disagree."""

from groundwork.evaluation.families import metamorphic


def test_sets() -> None:
    """Inclusion-exclusion and difference catch bad counts."""
    good = {"first": 5, "second": 4, "both": 2, "either": 7, "only": 3}
    assert not metamorphic.check("sets", good)
    assert metamorphic.check("sets", {**good, "either": 9}) == ("union",)
    assert metamorphic.check("sets", {**good, "only": 5}) == ("difference",)
    assert metamorphic.check("retail", {**good, "either": 9}) == ("union",)


def test_parts() -> None:
    """Parts must add up to their total."""
    assert not metamorphic.check("aggregate", {"total": 6, "a": 2, "b": 4})
    assert metamorphic.check("overlap", {"total": 9, "a": 2, "b": 4}) == (
        "parts",
    )
    assert not metamorphic.check("aggregate", {"total": 6})


def test_fiscal() -> None:
    """Quarters add to the year, and TTM at Q4 equals the year."""
    year = {"q1": 1.0, "q2": 2.0, "q3": 3.0, "q4": 4.0, "fy": 10.0}
    assert not metamorphic.check("fiscal", {**year, "ttm": 10.0})
    assert metamorphic.check("fiscal", {**year, "ttm": 11.0}) == ("trailing",)
    assert metamorphic.check("fiscal", {**year, "fy": 12.0, "ttm": 12.0}) == (
        "quarters",
    )


def test_identity() -> None:
    """PBT less tax, plus discontinued operations, is PAT."""
    assert not metamorphic.check("identity", {"pbt": 10, "tax": 3, "pat": 7})
    assert metamorphic.check("identity", {"pbt": 10, "tax": 3, "pat": 8}) == (
        "identity",
    )
    gone = {"pbt": 10, "tax": 3, "pat": 6, "discontinued": -1}
    assert not metamorphic.check("identity", gone)


def test_top() -> None:
    """The first-ranked value must be the largest."""
    assert not metamorphic.check("ranking", {"top": 9, "max": 9})
    assert metamorphic.check("ranking", {"top": 8, "max": 9}) == ("top",)


def test_skipped() -> None:
    """Relations lacking quantities, or families lacking them, pass."""
    assert not metamorphic.check("sets", {"first": 1})
    assert not metamorphic.check("fiscal", {"fy": 1})
    assert not metamorphic.check("identity", {})
    assert not metamorphic.check("ranking", {})
    assert not metamorphic.check("needle", {"anything": 1})
    assert metamorphic.relations("needle") == ()


def test_tolerance() -> None:
    """A tolerance forgives rounding in a subject's answers."""
    rounded = {"pbt": 10.0, "tax": 3.0, "pat": 7.004}
    assert metamorphic.check("identity", rounded) == ("identity",)
    assert not metamorphic.check("identity", rounded, tolerance=0.01)

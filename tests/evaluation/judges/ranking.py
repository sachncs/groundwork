# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the ranking judge."""

from groundwork.core import values
from groundwork.evaluation.judges import ranking
from tests.conformance import judges
from tests.evaluation.judges import result
from tests.evaluation.judges import trial


def test_conformance() -> None:
    """The answer must lead with the gold order."""
    judges.verify(
        ranking.Ranking(),
        trial("ranking", ["North", "South"]),
        result(("north", 9), ("south", 5), ("east", 1)),
        result(("south", 9), ("north", 5)),
    )


def test_short() -> None:
    """An answer listing fewer members than the gold fails."""
    verdict = ranking.Ranking().rule(
        trial("ranking", ["a", "b"]), values.Answer(text="a")
    )
    assert verdict.reason == "expected ['a', 'b'], found ['a']"

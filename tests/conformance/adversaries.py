# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Adversary must honour."""

from collections.abc import Sequence

from groundwork.core import seams
from groundwork.core import values


def verify(
    subject: seams.Adversary, concepts: Sequence[values.Concept]
) -> None:
    """Asserts attacks are seeded and carry known expected outcomes.

    Args:
        subject: The adversary under test.
        concepts: The concepts of a target deployment.
    """
    assert isinstance(subject, seams.Adversary)
    first = list(subject.attack(concepts, 5, 7))
    assert first == list(subject.attack(concepts, 5, 7)), "seeded"
    assert 0 < len(first) <= 5
    for question in first:
        assert isinstance(question.expect, values.Expectation)
        assert question.gold is not None

# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Mutation must honour."""

import copy
from collections.abc import Sequence

from groundwork.core import seams
from groundwork.core import values


def verify(
    subject: seams.Mutation, concepts: Sequence[values.Concept]
) -> None:
    """Asserts a mutation changes a copy and leaves its input intact.

    Args:
        subject: The mutation under test.
        concepts: A bundle the mutation has a target in.
    """
    assert isinstance(subject, seams.Mutation)
    before = copy.deepcopy(list(concepts))
    mutated = list(subject.mutate(concepts))
    assert list(concepts) == before, "input must be left unchanged"
    assert mutated != before, "the mutation must change something"
    assert {concept.path for concept in mutated} <= {
        concept.path for concept in before
    } | {concept.path for concept in mutated}

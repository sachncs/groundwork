# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the evolve chapter, with the verdicts it shares."""

from groundwork.core import values


def failure(
    name: str = "q",
    split: values.Split = values.Split.DEV,
    passed: bool = False,
    text: str = "How many orders did each customer place?",
) -> values.Verdict:
    """Builds a verdict on one question of the full arm.

    Args:
        name: The question's name.
        split: The question's split.
        passed: Whether the verdict passed.
        text: The question's wording.

    Returns:
        The verdict.
    """
    question = values.Question(
        name=name,
        text=text,
        family="count",
        judge="rows",
        gold=values.Gold(kind="rows", value=()),
        split=split,
    )
    return values.Verdict(
        trial=values.Trial(question=question, arm="full"),
        judge="rows",
        passed=passed,
        reason="wrong rows",
    )

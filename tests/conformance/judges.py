# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Judge must honour."""

from groundwork.core import seams
from groundwork.core import values


def verify(
    subject: seams.Judge,
    trial: values.Trial,
    right: values.Answer,
    wrong: values.Answer,
) -> None:
    """Asserts that a judge is deterministic and tells right from wrong.

    Args:
        subject: The judge under test.
        trial: A trial whose question the judge can score.
        right: An answer that meets the trial's expectation.
        wrong: An answer that does not.
    """
    assert isinstance(subject, seams.Judge)
    first = subject.rule(trial, right)
    assert first == subject.rule(trial, right), "rule must be pure"
    assert first.passed
    assert first.judge == subject.name
    assert first.trial == trial
    assert not subject.rule(trial, wrong).passed

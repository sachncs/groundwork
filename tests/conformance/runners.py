# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Runner must honour."""

from collections.abc import Sequence

from groundwork.core import seams
from groundwork.core import values


def verify(subject: seams.Runner, trials: Sequence[values.Trial]) -> None:
    """Asserts each trial runs at most once and results are repeatable.

    Args:
        subject: The runner under test.
        trials: The trials of a small evaluation.
    """
    assert isinstance(subject, seams.Runner)
    seen: list[values.Trial] = []

    def act(trial: values.Trial) -> values.Verdict:
        """Records the trial and passes it.

        Args:
            trial: The trial to run.

        Returns:
            A passing verdict for the trial.
        """
        seen.append(trial)
        return values.Verdict(trial=trial, judge="fake", passed=True)

    first = list(subject.run(trials, act))
    assert len(seen) == len(set(map(id, seen))) == len(first)
    assert all(verdict.trial in trials for verdict in first)
    second = list(subject.run(trials, act))
    assert [verdict.trial for verdict in first] == [
        verdict.trial for verdict in second
    ], "the same shard must give the same results"

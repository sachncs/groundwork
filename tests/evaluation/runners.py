# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the local and cloud runners."""

import threading

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.runners import cloud
from groundwork.evaluation.runners import local
from tests.conformance import runners

QUESTION = values.Question(
    name="q",
    text="?",
    family="f",
    judge="number",
    gold=values.Gold(kind="number", value=1),
)
TRIALS = [
    values.Trial(question=QUESTION, arm=arm, run=run)
    for run in range(5)
    for arm in ("full", "stripped")
]


def passing(trial: values.Trial) -> values.Verdict:
    """Passes any trial.

    Args:
        trial: The trial to run.

    Returns:
        A passing verdict.
    """
    return values.Verdict(trial=trial, judge="fake", passed=True)


def test_local() -> None:
    """The local runner honours the contract, sequential or threaded."""
    runners.verify(local.Local(), TRIALS)
    runners.verify(local.Local(parallel=4), TRIALS)


def test_order() -> None:
    """Threaded verdicts keep trial order, however threads finish."""
    names: set[str] = set()

    def slow(trial: values.Trial) -> values.Verdict:
        """Delays early trials so they finish last.

        Args:
            trial: The trial to run.

        Returns:
            A passing verdict.
        """
        threading.Event().wait(0.01 * (len(TRIALS) - TRIALS.index(trial)))
        names.add(threading.current_thread().name)
        return passing(trial)

    verdicts = local.Local(parallel=3).run(TRIALS, slow)
    assert [verdict.trial for verdict in verdicts] == TRIALS
    assert 1 < len(names) <= 3


def test_parallel() -> None:
    """A runner needs room for at least one trial."""
    with pytest.raises(errors.Invalid):
        local.Local(parallel=0)


def test_cloud() -> None:
    """Each task honours the contract on its own shard."""
    for index in range(3):
        environment = {cloud.INDEX: str(index), cloud.COUNT: "3"}
        runners.verify(cloud.Cloud(environment), TRIALS)


def test_shards() -> None:
    """Shards are disjoint, cover every trial and keep trial order."""
    covered: list[values.Trial] = []
    for index in range(4):
        environment = {cloud.INDEX: str(index), cloud.COUNT: "4"}
        shard = cloud.Cloud(environment).run(TRIALS, passing)
        trials = [verdict.trial for verdict in shard]
        assert trials == TRIALS[index::4]
        covered.extend(trials)
    assert sorted(covered, key=TRIALS.index) == TRIALS


def test_single() -> None:
    """Without the job's variables, one task runs everything."""
    runner = cloud.Cloud({})
    assert (runner.index, runner.count) == (0, 1)
    assert len(runner.run(TRIALS, passing)) == len(TRIALS)


def test_environment() -> None:
    """Malformed task variables are rejected."""
    for environment in (
        {cloud.INDEX: "one"},
        {cloud.COUNT: "0"},
        {cloud.INDEX: "2", cloud.COUNT: "2"},
        {cloud.INDEX: "-1", cloud.COUNT: "2"},
    ):
        with pytest.raises(errors.Invalid):
            cloud.Cloud(environment)

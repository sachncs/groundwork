# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the deployer ships only what the gate admitted."""

import pytest

from groundwork.core import errors
from groundwork.release import deploy
from groundwork.release import gate
from tests.release import sample

ADMITTED = gate.Decision(
    admitted=True,
    reasons=("every rule passed",),
    commit=sample.COMMIT,
    config=sample.CONFIG,
)


class Runner:
    """A command runner that records calls and fails on request.

    Attributes:
        calls: The commands run, in order.
        failing: The index of the call that exits non-zero, if any.
    """

    def __init__(self, failing: int | None = None) -> None:
        """Builds a runner.

        Args:
            failing: The index of the call that exits with 1.
        """
        self.calls: list[list[str]] = []
        self.failing = failing

    def run(self, argv: list[str]) -> int:
        """Records a command and returns its exit code.

        Args:
            argv: The command.

        Returns:
            1 for the failing call, else 0.
        """
        self.calls.append(argv)
        return 1 if len(self.calls) - 1 == self.failing else 0


def test_ship() -> None:
    """An admitted release runs every command in plan order."""
    runner = Runner()
    release = sample.release()
    names = deploy.Deployer(runner.run).ship(release, ADMITTED)
    assert names == [
        "build",
        "push",
        "service",
        "job",
        "grant scheduler",
        "trigger default",
    ]
    assert runner.calls == release.commands()


def test_failure() -> None:
    """The first failing step stops the deploy and is named."""
    runner = Runner(failing=2)
    deployer = deploy.Deployer(runner.run)
    with pytest.raises(errors.Error, match="step service: exit 1"):
        deployer.ship(sample.release(), ADMITTED)
    assert len(runner.calls) == 3


def test_refused() -> None:
    """A decision the gate did not admit ships nothing."""
    runner = Runner()
    refused = gate.Decision(
        admitted=False,
        reasons=("critical question c flipped to wrong",),
        commit=sample.COMMIT,
        config=sample.CONFIG,
    )
    with pytest.raises(errors.Invalid, match="critical question c"):
        deploy.Deployer(runner.run).ship(sample.release(), refused)
    assert not runner.calls


def test_mismatch() -> None:
    """A decision about another commit or config ships nothing."""
    runner = Runner()
    other = gate.Decision(
        admitted=True,
        reasons=("every rule passed",),
        commit="fedcba9",
        config=sample.CONFIG,
    )
    with pytest.raises(errors.Invalid, match="not commit 0123abc"):
        deploy.Deployer(runner.run).ship(sample.release(), other)
    assert not runner.calls


def test_rollback() -> None:
    """Rollback gives the traffic command without running it."""
    runner = Runner()
    command = deploy.Deployer(runner.run).rollback(
        sample.release(), "groundwork-00007-xyz"
    )
    assert command[:4] == ["gcloud", "run", "services", "update-traffic"]
    assert "--to-revisions=groundwork-00007-xyz=100" in command
    assert not runner.calls

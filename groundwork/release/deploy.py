# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Deploy: shipping a release the gate admitted.

A deployer runs the plan's commands in order through an injected
runner, so tests and dry runs never touch a cloud. It refuses a
release the gate did not admit, or one whose commit or configuration
differs from what the gate judged, and it stops at the first command
that fails, naming the step. Rollback is by revision: it gives the
command that moves all traffic back.

For example:

    >>> from groundwork.release import deploy, gate, plan
    >>> release = plan.Release(
    ...     project="acme", region="us-central1", service="groundwork",
    ...     job="groundwork-job",
    ...     image="us-docker.pkg.dev/acme/images/groundwork",
    ...     account="server@acme.iam.gserviceaccount.com",
    ...     commit="0123abc", config="c0ffee42", mode="group",
    ...     auth="invoker", groups=("analysts@acme.com",),
    ...     scheduler="scheduler@acme.iam.gserviceaccount.com",
    ...     worker="worker@acme.iam.gserviceaccount.com")
    >>> decision = gate.Decision(True, ("all rules passed",),
    ...                          commit="0123abc", config="c0ffee42")
    >>> seen = []
    >>> deployer = deploy.Deployer(lambda argv: seen.append(argv) or 0)
    >>> names = deployer.ship(release, decision)
    >>> names[4:]
    ['grant analysts@acme.com', 'grant scheduler', 'trigger default']
    >>> seen[2][:4]
    ['gcloud', 'run', 'deploy', 'groundwork']
"""

import shlex
from collections.abc import Callable

from groundwork.core import errors
from groundwork.release import gate
from groundwork.release import plan


class Deployer:
    """Runs a release's commands, only once the gate has admitted it.

    Attributes:
        run: Runs one command and returns its exit code.
    """

    def __init__(self, run: Callable[[list[str]], int]) -> None:
        """Builds a deployer around a command runner.

        Args:
            run: Runs one command, given as an argument list, and
                returns its exit code.
        """
        self.run = run

    def ship(
        self, release: plan.Release, decision: gate.Decision
    ) -> list[str]:
        """Ships a release, step by step.

        Each command runs through the runner, in plan order; the
        first non-zero exit stops the deploy.

        Args:
            release: The release to ship.
            decision: The gate's decision on the release's evidence.

        Returns:
            The names of the steps run, in order.

        Raises:
            groundwork.core.errors.Invalid: The gate did not admit the
                release, or judged another commit or configuration.
            groundwork.core.errors.Error: A step exited non-zero.
        """
        if not decision.admitted:
            reasons = "; ".join(decision.reasons)
            raise errors.Invalid(f"the gate did not admit it: {reasons}")
        judged = (decision.commit, decision.config)
        if judged != (release.commit, release.config):
            raise errors.Invalid(
                f"the gate judged commit {decision.commit} with config"
                f" {decision.config}, not commit {release.commit} with"
                f" config {release.config}"
            )
        names = []
        for step in release.steps():
            code = self.run(list(step.argv))
            if code != 0:
                raise errors.Error(
                    f"deploy stopped at step {step.name}: exit {code} from"
                    f" {shlex.join(step.argv)}"
                )
            names.append(step.name)
        return names

    def rollback(self, release: plan.Release, revision: str) -> list[str]:
        """Gives the command that moves all traffic to an old revision.

        The command is returned, not run, so a person can confirm it.
        Each revision carries the labels of its commit and config
        hash, which say what the rollback restores.

        Args:
            release: The release whose service rolls back.
            revision: The revision to restore.

        Returns:
            The traffic command.

        Raises:
            groundwork.core.errors.Invalid: The revision does not
                belong to the release's service.
        """
        return release.traffic(revision)

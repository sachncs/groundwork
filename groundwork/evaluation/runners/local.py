# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Local: running every trial on this machine.

Trials run one after another, or in a bounded pool of threads when
parallel is above one. Each trial is one act call with nothing shared
between calls, and the verdicts come back in trial order whatever
order the threads finish in.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.runners import local
    >>> question = values.Question(
    ...     name="q", text="?", family="f", judge="number",
    ...     gold=values.Gold(kind="number", value=1))
    >>> trials = [values.Trial(question=question, arm=arm)
    ...           for arm in ("full", "stripped")]
    >>> verdicts = local.Local(parallel=4).run(
    ...     trials, lambda trial: values.Verdict(trial, "fake", True))
    >>> [verdict.trial.arm for verdict in verdicts]
    ['full', 'stripped']
"""

from collections.abc import Callable, Sequence
from concurrent import futures

from groundwork.core import errors
from groundwork.core import values


class Local:
    """Runs all trials in this process, sequentially or in threads.

    Attributes:
        name: The runner's name.
        parallel: The most trials that run at once.
    """

    name = "local"

    def __init__(self, parallel: int = 1) -> None:
        """Creates a runner with a bound on concurrent trials.

        Args:
            parallel: The most trials that run at once; one runs them
                sequentially.

        Raises:
            groundwork.core.errors.Invalid: parallel is below one.
        """
        if parallel < 1:
            raise errors.Invalid(f"parallel must be positive: {parallel}")
        self.parallel = parallel

    def run(
        self,
        trials: Sequence[values.Trial],
        act: Callable[[values.Trial], values.Verdict],
    ) -> Sequence[values.Verdict]:
        """Runs every trial once and returns the verdicts in order.

        Args:
            trials: All trials of the evaluation.
            act: Runs one trial and returns its verdict.

        Returns:
            One verdict per trial, in trial order.
        """
        if self.parallel == 1 or len(trials) < 2:
            return [act(trial) for trial in trials]
        with futures.ThreadPoolExecutor(max_workers=self.parallel) as pool:
            return list(pool.map(act, trials))

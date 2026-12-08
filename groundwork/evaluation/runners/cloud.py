# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Cloud: running one shard of a Cloud Run job.

A Cloud Run job starts many tasks, and each learns its place from the
environment: CLOUD_RUN_TASK_INDEX and CLOUD_RUN_TASK_COUNT. Trial i
belongs to the shard i modulo the count, so every task takes a
disjoint, deterministic share and together they cover every trial.
The environment comes in through the constructor; absent variables
mean a single task.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.runners import cloud
    >>> question = values.Question(
    ...     name="q", text="?", family="f", judge="number",
    ...     gold=values.Gold(kind="number", value=1))
    >>> trials = [values.Trial(question=question, arm="full", run=run)
    ...           for run in range(5)]
    >>> runner = cloud.Cloud(
    ...     {"CLOUD_RUN_TASK_INDEX": "1", "CLOUD_RUN_TASK_COUNT": "2"})
    >>> verdicts = runner.run(
    ...     trials, lambda trial: values.Verdict(trial, "fake", True))
    >>> [verdict.trial.run for verdict in verdicts]
    [1, 3]
"""

from collections.abc import Callable, Mapping, Sequence

from groundwork.core import errors
from groundwork.core import values

INDEX = "CLOUD_RUN_TASK_INDEX"
COUNT = "CLOUD_RUN_TASK_COUNT"


def read(environment: Mapping[str, str], variable: str, default: int) -> int:
    """Reads one whole-number environment variable.

    Args:
        environment: The task's environment.
        variable: The variable's name.
        default: The value when the variable is absent.

    Returns:
        The variable's value.

    Raises:
        groundwork.core.errors.Invalid: The value is not a number.
    """
    text = environment.get(variable)
    if text is None:
        return default
    try:
        return int(text)
    except ValueError as error:
        raise errors.Invalid(f"{variable} is {text!r}") from error


class Cloud:
    """Runs the shard of trials that belongs to this Cloud Run task.

    Attributes:
        name: The runner's name.
        index: This task's shard, starting at zero.
        count: How many tasks share the trials.
    """

    name = "cloud"

    def __init__(self, environment: Mapping[str, str]) -> None:
        """Creates a runner for the task the environment describes.

        Args:
            environment: The task's environment, such as os.environ.

        Raises:
            groundwork.core.errors.Invalid: The index or count is not a
                number, the count is below one, or the index is not
                below the count.
        """
        self.index = read(environment, INDEX, 0)
        self.count = read(environment, COUNT, 1)
        if self.count < 1 or not 0 <= self.index < self.count:
            raise errors.Invalid(f"task {self.index} of {self.count}")

    def run(
        self,
        trials: Sequence[values.Trial],
        act: Callable[[values.Trial], values.Verdict],
    ) -> Sequence[values.Verdict]:
        """Runs this task's shard of the trials, in trial order.

        Args:
            trials: All trials of the evaluation.
            act: Runs one trial and returns its verdict.

        Returns:
            The verdicts of the trials in this task's shard.
        """
        return [
            act(trial)
            for place, trial in enumerate(trials)
            if place % self.count == self.index
        ]

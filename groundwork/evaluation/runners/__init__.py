# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Runners: where trials execute.

Each module holds one runner, a class named for the module's word,
and each class satisfies the Runner seam. A runner calls act once per
trial it is responsible for, shares no state between trials, and
returns verdicts in trial order, so the same shard always gives the
same results. Local runs every trial on this machine; Cloud runs one
shard of a Cloud Run job.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.runners import local
    >>> question = values.Question(
    ...     name="q", text="?", family="f", judge="number",
    ...     gold=values.Gold(kind="number", value=1))
    >>> trials = [values.Trial(question=question, arm="full", run=run)
    ...           for run in range(3)]
    >>> verdicts = local.Local().run(
    ...     trials, lambda trial: values.Verdict(trial, "fake", True))
    >>> [verdict.trial.run for verdict in verdicts]
    [0, 1, 2]
"""

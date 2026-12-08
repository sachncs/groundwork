# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Judges: the deterministic scorers that rule on each trial.

Each module holds one judge, a class named for the module's word, and
each class satisfies the Judge seam: rule is a pure function of the
trial and the answer, and no model is ever consulted. A question names
its judge; the harness also applies the grounding judge to every
answered numeric question.

Judges read a malformed gold value as a broken question and raise
groundwork.core.errors.Invalid, which the harness turns into a failing
verdict with the reason.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.judges import refusal
    >>> question = values.Question(
    ...     name="q", text="PAT in FY2019?", family="refusal",
    ...     judge="refusal", gold=values.Gold(kind="outcome", value=None),
    ...     expect=values.Expectation.REFUSED)
    >>> trial = values.Trial(question=question, arm="full")
    >>> answer = values.Answer(text="Not available.", refused=True)
    >>> refusal.Refusal().rule(trial, answer).passed
    True
"""

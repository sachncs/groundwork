# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Harness: the orchestrator that stages trials and gathers verdicts.

The harness expands questions into trials, one per question, arm and
run; hands them to a runner; and, for each trial, has the arm answer
as the question's principal and the question's judge rule on the
answer. Every answered numeric question is also ruled on by the
grounding judge, so an invented number fails however right the rest
is. A failure of the system under test becomes a failing verdict with
its reason, never a crashed run. Pools stay separate in the report.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation import harness
    >>> from groundwork.evaluation.judges import grounding, number
    >>> from groundwork.evaluation.runners import local
    >>> class Echo:
    ...     name = "full"
    ...     def answer(self, question, principal):
    ...         receipt = values.Receipt("ledger", "SELECT 7",
    ...                                  rows=((7,),))
    ...         return values.Answer("7", (7.0,), (receipt,))
    >>> question = values.Question(
    ...     name="q", text="?", family="math", judge="number",
    ...     gold=values.Gold(kind="number", value=7))
    >>> evaluation = harness.Harness(
    ...     arms={"full": Echo()},
    ...     judges={"number": number.Number(),
    ...             "grounding": grounding.Grounding()},
    ...     runner=local.Local(),
    ...     principals=lambda identity: values.Principal("tester"))
    >>> result = evaluation.run({"gold": [question]}, runs=3)
    >>> result.accuracy("full", values.Split.DEV)
    1.0
"""

import zlib
from collections.abc import Callable, Mapping, Sequence

from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.evaluation import report

GROUNDING = "grounding"


def derive(seed: int, question: values.Question, run: int) -> int:
    """Derives a trial's seed, shared by every arm for fair pairing.

    Args:
        seed: The evaluation's seed.
        question: The question.
        run: The repetition index.

    Returns:
        A stable seed for the question and run.
    """
    return zlib.crc32(f"{seed}/{question.name}/{run}".encode())


def numeric(question: values.Question, answer: values.Answer) -> bool:
    """Reports whether an answer must pass the grounding judge too.

    That is an answered question whose answer was not refused and
    which either asks for a number or states numbers.

    Args:
        question: The question asked.
        answer: The answer given.

    Returns:
        True when the grounding judge applies.
    """
    return (
        question.expect == values.Expectation.ANSWERED
        and not answer.refused
        and (question.gold.kind == "number" or bool(answer.numbers))
    )


class Harness:
    """Stages trials, runs them in isolation and gathers the verdicts.

    Attributes:
        arms: The arms by name.
        judges: The judges by name, including the grounding judge.
        runner: Where the trials run.
        principals: Gives the principal for a question's identity,
            or the default principal for None.
    """

    def __init__(
        self,
        arms: Mapping[str, seams.Arm],
        judges: Mapping[str, seams.Judge],
        runner: seams.Runner,
        principals: Callable[[str | None], values.Principal],
    ) -> None:
        """Creates a harness from its collaborators.

        Args:
            arms: The arms by name.
            judges: The judges by name; one must be "grounding".
            runner: Where the trials run.
            principals: Gives the principal for a question's identity.

        Raises:
            groundwork.core.errors.Invalid: No grounding judge is given.
        """
        if GROUNDING not in judges:
            raise errors.Invalid("the harness needs the grounding judge")
        self.arms = arms
        self.judges = judges
        self.runner = runner
        self.principals = principals

    def stage(
        self,
        questions: Sequence[values.Question],
        arms: Sequence[str],
        runs: int,
        seed: int,
    ) -> list[values.Trial]:
        """Creates one trial per question, run and arm.

        Trials of the same question and run share a seed across arms,
        so arms are compared on equal terms.

        Args:
            questions: The questions to ask.
            arms: The names of the arms to ask them of.
            runs: How many times to ask each question of each arm.
            seed: The evaluation's seed.

        Returns:
            The trials, question by question, then run, then arm.

        Raises:
            groundwork.core.errors.Invalid: An arm is unknown or runs
                is below one.
        """
        unknown = [arm for arm in arms if arm not in self.arms]
        if unknown or runs < 1:
            raise errors.Invalid(f"cannot stage {runs} runs of {unknown}")
        return [
            values.Trial(
                question=question,
                arm=arm,
                run=run,
                seed=derive(seed, question, run),
            )
            for question in questions
            for run in range(runs)
            for arm in arms
        ]

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Has the question's judge, and grounding if due, rule.

        Args:
            trial: The trial.
            answer: The arm's answer.

        Returns:
            The question judge's verdict, or a failing grounding
            verdict that also carries the question judge's reason.

        Raises:
            groundwork.core.errors.Invalid: The question's gold does
                not fit its judge.
        """
        question = trial.question
        verdict = self.judges[question.judge].rule(trial, answer)
        if question.judge == GROUNDING or not numeric(question, answer):
            return verdict
        check = self.judges[GROUNDING].rule(trial, answer)
        if check.passed:
            return verdict
        return values.Verdict(
            trial=trial,
            judge=check.judge,
            passed=False,
            reason=f"{check.reason}; {verdict.judge}: {verdict.reason}",
            answer=answer,
        )

    def act(self, trial: values.Trial) -> values.Verdict:
        """Runs one trial: answers as the principal, then rules.

        Any Groundwork error becomes a failing verdict with the error
        as its reason. The verdict holds no answer when answering
        itself failed, which counts against the run's health.

        Args:
            trial: The trial to run.

        Returns:
            The trial's verdict.
        """
        question = trial.question
        answer: values.Answer | None = None
        try:
            principal = self.principals(question.identity)
            answer = self.arms[trial.arm].answer(question, principal)
            return self.rule(trial, answer)
        except errors.Error as error:
            return values.Verdict(
                trial=trial,
                judge=question.judge,
                passed=False,
                reason=f"{type(error).__name__}: {error}",
                answer=answer,
            )

    def run(
        self,
        questions: Mapping[str, Sequence[values.Question]],
        runs: int = 3,
        seed: int = 0,
    ) -> report.Report:
        """Asks every question of every arm and reports the verdicts.

        Args:
            questions: The questions by pool, such as "gold",
                "adversarial" and "synthetic".
            runs: How many times to ask each question of each arm.
            seed: The evaluation's seed, for trials and statistics.

        Returns:
            The report of every verdict this runner produced.

        Raises:
            groundwork.core.errors.Invalid: A question name repeats, a
                question names an unknown judge, or runs is below one.
        """
        pools: dict[str, str] = {}
        flat: list[values.Question] = []
        for pool, members in questions.items():
            for question in members:
                if question.name in pools:
                    raise errors.Invalid(f"question {question.name} repeats")
                if question.judge not in self.judges:
                    raise errors.Invalid(f"unknown judge {question.judge}")
                pools[question.name] = pool
                flat.append(question)
        trials = self.stage(flat, list(self.arms), runs, seed)
        verdicts = self.runner.run(trials, self.act)
        return report.Report(verdicts=tuple(verdicts), pools=pools, seed=seed)

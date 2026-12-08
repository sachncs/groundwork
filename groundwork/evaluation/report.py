# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Report: the evaluation's output, for people and for machines.

A report holds every verdict of a run and derives the numbers from
them: accuracy per arm and split, the paired lift between two arms
with its interval and resolution, the questions that flipped, and the
run's health. Accuracy and lift are shown per pool. A question
counts toward the gate by its gold's oracle, wherever its pool is:
construction and authority gold count, dual gold counts only once its
family's metamorphic relations hold and its audit passed, and any
question marked as not gating is shown but never counted. When too
many trials produced no output the headline is withheld.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation import report
    >>> question = values.Question(
    ...     name="q", text="?", family="f", judge="number",
    ...     gold=values.Gold(kind="number", value=1))
    >>> answer = values.Answer(text="1")
    >>> verdicts = tuple(
    ...     values.Verdict(values.Trial(question, arm, run), "number",
    ...                    passed, answer=answer)
    ...     for arm, passed in (("full", True), ("stripped", False))
    ...     for run in range(3))
    >>> result = report.Report(verdicts=verdicts, resamples=100)
    >>> result.accuracy("full", values.Split.DEV)
    1.0
    >>> result.flips("stripped", "full")
    {'q': 'fixed'}
"""

import dataclasses
import json
from collections.abc import Mapping, Sequence
from typing import Any

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import statistics
from groundwork.evaluation.families import metamorphic

GOLD = "gold"
ALL = "all"
TRUSTED = frozenset({"construction", "authority"})
DUAL = "dual"


@dataclasses.dataclass(frozen=True, slots=True)
class Audit:
    """The checks one family's dual gold has passed.

    Dual gold is two solvers agreeing, which alone never gates. It
    gates only when both checks here passed.

    Attributes:
        relations: True when the family's metamorphic relations hold
            on its gold.
        passed: True when the sample people audited passed.
    """

    relations: bool = False
    passed: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class Report:
    """Every verdict of one run, and the numbers derived from them.

    Attributes:
        verdicts: The verdicts, in trial order.
        pools: The pool of each question, by question name. A
            question not listed belongs to the gold pool.
        trials: The trials the run was responsible for, so trials
            that never returned count against health. Empty means
            the trials of the verdicts.
        seed: The seed for bootstrap resampling.
        resamples: How many bootstrap resamples each lift draws.
        audits: The checks each family's dual gold passed, by family
            name. A family not listed has passed none.
    """

    verdicts: tuple[values.Verdict, ...]
    pools: Mapping[str, str] = dataclasses.field(default_factory=dict)
    trials: tuple[values.Trial, ...] = ()
    seed: int = 0
    resamples: int = 10000
    audits: Mapping[str, Audit] = dataclasses.field(default_factory=dict)

    def arms(self) -> tuple[str, ...]:
        """Lists the arms in the order they first appear.

        Returns:
            The arm names; the first is the product.
        """
        return tuple(
            dict.fromkeys(verdict.trial.arm for verdict in self.verdicts)
        )

    def place(self, question: values.Question) -> str:
        """Names the pool a question belongs to.

        Args:
            question: A question of the run.

        Returns:
            The pool's name.
        """
        return self.pools.get(question.name, GOLD)

    def counts(self, question: values.Question) -> bool:
        """Reports whether a question counts toward the gate.

        The pool does not matter. A question marked as not gating
        never counts. Construction and authority gold count. Dual
        gold counts only when its family has metamorphic relations,
        they hold, and its audit passed. Any other gold never counts.

        Args:
            question: A question of the run.

        Returns:
            True when the question gates.
        """
        if not question.gates:
            return False
        oracle = question.gold.oracle
        if oracle in TRUSTED:
            return True
        if oracle != DUAL or not metamorphic.relations(question.family):
            return False
        audit = self.audits.get(question.family, Audit())
        return audit.relations and audit.passed

    def outcomes(
        self,
        arm: str,
        split: values.Split | None = None,
        pool: str | None = None,
        gating: bool = True,
    ) -> dict[str, bool]:
        """Rules each question correct or not for one arm, by majority.

        Args:
            arm: The arm.
            split: The split to keep, or None for every split.
            pool: The pool to keep, or None for every pool.
            gating: True to keep only questions that count toward
                the gate.

        Returns:
            Whether each question was correct, by question name, in
            name order.
        """
        runs: dict[str, list[values.Verdict]] = {}
        for verdict in self.verdicts:
            question = verdict.trial.question
            if (
                verdict.trial.arm != arm
                or (split is not None and question.split != split)
                or (pool is not None and self.place(question) != pool)
                or (gating and not self.counts(question))
            ):
                continue
            runs.setdefault(question.name, []).append(verdict)
        return {name: statistics.majority(runs[name]) for name in sorted(runs)}

    def accuracy(
        self, arm: str, split: values.Split, pool: str | None = None
    ) -> float:
        """Measures the share of gating questions an arm got right.

        Args:
            arm: The arm.
            split: The split.
            pool: The pool, or None for every pool.

        Returns:
            The share of questions correct by majority of runs.

        Raises:
            groundwork.core.errors.Invalid: No gating question matches.
        """
        found = self.outcomes(arm, split, pool)
        if not found:
            where = pool or ALL
            raise errors.Invalid(f"no {where} {split.value} questions")
        return sum(found.values()) / len(found)

    def pairs(
        self,
        first: str,
        second: str,
        split: values.Split,
        pool: str | None = None,
    ) -> tuple[list[bool], list[bool]]:
        """Lines up two arms' outcomes on the gating questions both ran.

        Args:
            first: One arm.
            second: The other arm.
            split: The split.
            pool: The pool, or None for every pool.

        Returns:
            Each arm's outcomes, question by question in name order.
        """
        one = self.outcomes(first, split, pool)
        two = self.outcomes(second, split, pool)
        names = [name for name in one if name in two]
        return [one[name] for name in names], [two[name] for name in names]

    def lift(
        self,
        first: str,
        second: str,
        split: values.Split,
        pool: str | None = None,
    ) -> statistics.Interval:
        """Estimates how much more accurate one arm is than another.

        Args:
            first: The arm whose accuracy comes first.
            second: The arm it is compared with.
            split: The split.
            pool: The pool, or None for every pool.

        Returns:
            The paired accuracy difference with its 90% interval.

        Raises:
            groundwork.core.errors.Invalid: The arms share no gating
                question.
        """
        one, two = self.pairs(first, second, split, pool)
        return statistics.lift(one, two, self.seed, self.resamples)

    def resolution(
        self,
        first: str,
        second: str,
        split: values.Split,
        pool: str | None = None,
    ) -> float:
        """Gives the smallest lift these questions can resolve.

        Args:
            first: One arm.
            second: The other arm.
            split: The split.
            pool: The pool, or None for every pool.

        Returns:
            The interval half-width implied by the discordant share.

        Raises:
            groundwork.core.errors.Invalid: The arms share no gating
                question.
        """
        one, two = self.pairs(first, second, split, pool)
        discordant = sum(1 for left, right in zip(one, two) if left != right)
        return statistics.resolution(discordant / max(len(one), 1), len(one))

    def flips(
        self, before: str, after: str, pool: str | None = None
    ) -> dict[str, str]:
        """Names the questions whose outcome moved between two arms.

        A question is "fixed" when it is wrong before and right after,
        "broken" when it is right before and wrong after, and
        "unstable" when the majority holds but the runs of either arm
        disagree. Steady questions are left out. Questions that do not
        gate are included.

        Args:
            before: The arm compared from, such as the deployed one.
            after: The arm compared to, such as the candidate.
            pool: The pool to keep, or None for every pool.

        Returns:
            The flip of each question that moved, by question name.
        """
        one = self.outcomes(before, None, pool, gating=False)
        two = self.outcomes(after, None, pool, gating=False)
        steady = self.steady()
        found: dict[str, str] = {}
        for name in [name for name in one if name in two]:
            if one[name] != two[name]:
                found[name] = "fixed" if two[name] else "broken"
            elif not (steady[(before, name)] and steady[(after, name)]):
                found[name] = "unstable"
        return found

    def steady(self) -> dict[tuple[str, str], bool]:
        """Reports whether every run of a question agreed, per arm.

        Returns:
            For each arm and question name, True when all its runs
            passed or all failed.
        """
        seen: dict[tuple[str, str], set[bool]] = {}
        for verdict in self.verdicts:
            mark = (verdict.trial.arm, verdict.trial.question.name)
            seen.setdefault(mark, set()).add(verdict.passed)
        return {mark: len(found) == 1 for mark, found in seen.items()}

    def health(self) -> float:
        """Measures the share of trials that produced no output.

        Returns:
            The share, from zero to one.
        """
        trials = self.trials or tuple(
            verdict.trial for verdict in self.verdicts
        )
        return statistics.health(trials, self.verdicts)

    def withheld(self) -> bool:
        """Reports whether the headline must be withheld.

        Returns:
            True when more than five percent of trials gave no output.
        """
        return self.health() > statistics.CEILING

    def sections(self) -> list[tuple[str | None, values.Split]]:
        """Lists the pool and split pairs that hold gating questions.

        When gating questions come from more than one pool, a section
        of every pool together follows, since the gate weighs them
        together.

        Returns:
            The pairs, pools in first appearance and splits in order;
            None stands for every pool.
        """
        found = dict.fromkeys(
            (self.place(verdict.trial.question), verdict.trial.question.split)
            for verdict in self.verdicts
            if self.counts(verdict.trial.question)
        )
        pools: list[str | None] = list(dict.fromkeys(p for p, _ in found))
        if len(pools) > 1:
            pools.append(None)
        splits = {split for _, split in found}
        return [
            (pool, split)
            for pool in pools
            for split in values.Split
            if (pool, split) in found or (pool is None and split in splits)
        ]

    def headline(self) -> dict[str, list[dict[str, Any]]]:
        """Computes the gate numbers: accuracy and lift.

        Returns:
            Accuracy per pool, split and arm, and the lift of the first
            arm over each other arm with its interval and resolution.
        """
        arms = self.arms()
        accuracy: list[dict[str, Any]] = []
        lifts: list[dict[str, Any]] = []
        for pool, split in self.sections():
            for arm in arms:
                found = self.outcomes(arm, split, pool)
                if found:
                    accuracy.append(
                        {
                            "pool": pool or ALL,
                            "split": split.value,
                            "arm": arm,
                            "questions": len(found),
                            "accuracy": sum(found.values()) / len(found),
                        }
                    )
            for other in arms[1:]:
                if not self.pairs(arms[0], other, split, pool)[0]:
                    continue
                interval = self.lift(arms[0], other, split, pool)
                lifts.append(
                    {
                        "pool": pool or ALL,
                        "split": split.value,
                        "first": arms[0],
                        "second": other,
                        "estimate": interval.estimate,
                        "low": interval.low,
                        "high": interval.high,
                        "resolution": self.resolution(
                            arms[0], other, split, pool
                        ),
                    }
                )
        return {"accuracy": accuracy, "lifts": lifts}

    def questions(self) -> list[dict[str, Any]]:
        """Summarizes every question, gating or not, for each arm.

        Returns:
            One entry per question in first appearance order, with its
            pool, split, whether it counts toward the gate, and runs
            passed per arm.
        """
        found: dict[str, dict[str, Any]] = {}
        for verdict in self.verdicts:
            question = verdict.trial.question
            entry = found.setdefault(
                question.name,
                {
                    "name": question.name,
                    "pool": self.place(question),
                    "split": question.split.value,
                    "gates": self.counts(question),
                    "arms": {},
                },
            )
            tally = entry["arms"].setdefault(
                verdict.trial.arm, {"passed": 0, "runs": 0}
            )
            tally["runs"] += 1
            tally["passed"] += int(verdict.passed)
        return list(found.values())

    def summary(self) -> dict[str, Any]:
        """Gathers everything the renderings show.

        Returns:
            Health, the headline (None when withheld), flips of each
            arm against the first, every question and every failure.
        """
        arms = self.arms()
        return {
            "health": self.health(),
            "withheld": self.withheld(),
            "headline": None if self.withheld() else self.headline(),
            "flips": [
                {"before": other, "after": arms[0], "flips": flips}
                for other in arms[1:]
                if (flips := self.flips(other, arms[0]))
            ],
            "questions": self.questions(),
            "failures": [
                {
                    "question": verdict.trial.question.name,
                    "arm": verdict.trial.arm,
                    "run": verdict.trial.run,
                    "judge": verdict.judge,
                    "reason": verdict.reason,
                }
                for verdict in self.verdicts
                if not verdict.passed
            ],
        }

    def json(self) -> str:
        """Renders the report as JSON for machines.

        Returns:
            The summary as indented JSON.
        """
        return json.dumps(self.summary(), indent=2)

    def markdown(self) -> str:
        """Renders the report as Markdown for people.

        Returns:
            The report: health, the headline unless withheld, flips,
            every question and every failure.
        """
        summary = self.summary()
        health = summary["health"]
        lines = [
            "# Evaluation report",
            "",
            f"Health: {health:.1%} of trials gave no output.",
        ]
        if summary["withheld"]:
            lines += [
                "",
                "**Headline withheld:** more than"
                f" {statistics.CEILING:.0%} of trials gave no output.",
            ]
        else:
            lines += render(summary["headline"])
        for flip in summary["flips"]:
            before, after = flip["before"], flip["after"]
            lines += ["", f"## Flips from {before} to {after}", ""]
            lines += ["| Question | Flip |", "|---|---|"]
            lines += [
                f"| {name} | {how} |" for name, how in flip["flips"].items()
            ]
        lines += tabulate(self.arms(), summary["questions"])
        lines += failures(summary["failures"])
        return "\n".join(lines) + "\n"


def render(headline: Mapping[str, list[dict[str, Any]]]) -> list[str]:
    """Renders the headline numbers as Markdown tables.

    Args:
        headline: Accuracy and lift entries, as Report.headline gives.

    Returns:
        The lines of the accuracy and lift sections.
    """
    lines = ["", "## Accuracy", ""]
    lines += [
        "| Pool | Split | Arm | Questions | Accuracy |",
        "|---|---|---|---|---|",
    ]
    for entry in headline["accuracy"]:
        pool, split, arm = entry["pool"], entry["split"], entry["arm"]
        count, accuracy = entry["questions"], entry["accuracy"]
        lines.append(
            f"| {pool} | {split} | {arm} | {count} | {accuracy:.1%} |"
        )
    if not headline["lifts"]:
        return lines
    lines += ["", "## Lift", ""]
    lines += [
        "| Pool | Split | Arms | Lift | 90% interval | Resolution |",
        "|---|---|---|---|---|---|",
    ]
    for entry in headline["lifts"]:
        pool, split = entry["pool"], entry["split"]
        first, second = entry["first"], entry["second"]
        estimate, low, high = entry["estimate"], entry["low"], entry["high"]
        resolution = entry["resolution"]
        lines.append(
            f"| {pool} | {split} | {first} over {second} | {estimate:+.1%}"
            f" | {low:+.1%} to {high:+.1%} | ±{resolution:.1%} |"
        )
    return lines


def tabulate(arms: Sequence[str], entries: list[dict[str, Any]]) -> list[str]:
    """Renders every question as a Markdown table, gating or not.

    Args:
        arms: The arms, one column each.
        entries: The questions, as Report.questions gives them.

    Returns:
        The lines of the questions section.
    """
    lines = ["", "## Questions", ""]
    lines.append(
        "| Question | Pool | Split | Gates | " + " | ".join(arms) + " |"
    )
    lines.append("|---" * (4 + len(arms)) + "|")
    for entry in entries:
        cells = []
        for arm in arms:
            tally = entry["arms"].get(arm, {})
            passed, runs = tally.get("passed"), tally.get("runs")
            cells.append(f"{passed}/{runs}" if tally else "-")
        name, pool, split = entry["name"], entry["pool"], entry["split"]
        gates = "yes" if entry["gates"] else "no"
        lines.append(
            f"| {name} | {pool} | {split} | {gates} | "
            + " | ".join(cells)
            + " |"
        )
    return lines


def failures(entries: list[dict[str, Any]]) -> list[str]:
    """Renders every failing verdict with its reason.

    Args:
        entries: The failures, as Report.summary gives them.

    Returns:
        The lines of the failures section, empty when none failed.
    """
    if not entries:
        return []
    lines = ["", "## Failures", ""]
    lines += [
        "| Question | Arm | Run | Judge | Reason |",
        "|---|---|---|---|---|",
    ]
    for entry in entries:
        question, arm, run = entry["question"], entry["arm"], entry["run"]
        judge, reason = entry["judge"], entry["reason"]
        lines.append(f"| {question} | {arm} | {run} | {judge} | {reason} |")
    return lines

# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Report: what evolve learned from the development failures.

Evolve learns only from the development split. Holdout verdicts
belong to the deploy gate, so summarize ignores them, along with
every verdict that passed. Each remaining failure is explained by an
injected callable, usually classify.classify over the trial's gold
and trajectory, and paired with the proposal for its class. The
summary renders as Markdown for the person who writes the fix.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evolve import classify, report
    >>> def ask(name, split):
    ...     question = values.Question(
    ...         name=name, text="?", family="f", judge="number",
    ...         gold=values.Gold(kind="number", value=1), split=split)
    ...     return values.Verdict(values.Trial(question, "full"),
    ...                           "number", False, "wrong")
    >>> verdicts = [ask("dev", values.Split.DEV),
    ...             ask("held", values.Split.HOLDOUT)]
    >>> summary = report.summarize(
    ...     verdicts, lambda verdict: (classify.Class.JOIN, ["a", "b"]))
    >>> [finding.verdict.trial.question.name
    ...  for finding in summary.findings]
    ['dev']
    >>> summary.counts()
    {'join': 1}
"""

import dataclasses
from collections.abc import Callable, Sequence

from groundwork.core import values
from groundwork.evolve import classify
from groundwork.evolve import proposals

Explain = Callable[[values.Verdict], tuple[classify.Class, Sequence[str]]]


@dataclasses.dataclass(frozen=True, slots=True)
class Finding:
    """One development failure, its class and the proposed edit.

    Attributes:
        verdict: The failing verdict.
        cause: The failure's class.
        proposal: The kind of edit that would fix it.
    """

    verdict: values.Verdict
    cause: classify.Class
    proposal: proposals.Proposal


@dataclasses.dataclass(frozen=True, slots=True)
class Summary:
    """Every development failure with its class and proposal.

    Attributes:
        findings: The findings, in verdict order.
    """

    findings: tuple[Finding, ...]

    def counts(self) -> dict[str, int]:
        """Counts the failures of each class that occurred.

        Returns:
            The count by class value, in the order classes are tested.
        """
        found = {cause.value: 0 for cause in classify.Class}
        for finding in self.findings:
            found[finding.cause.value] += 1
        return {cause: total for cause, total in found.items() if total}

    def markdown(self) -> str:
        """Renders the summary as Markdown for people.

        Returns:
            A count of failures by class and a table of every
            failure with its proposed edit.
        """
        lines = ["# Evolve report", ""]
        if not self.findings:
            return "\n".join(lines + ["No development failures."]) + "\n"
        lines += ["## Classes", "", "| Class | Failures |", "|---|---|"]
        lines += [
            f"| {cause} | {total} |" for cause, total in self.counts().items()
        ]
        lines += ["", "## Failures", ""]
        lines += [
            "| Question | Arm | Run | Class | Edit | Targets | Rationale |",
            "|---|---|---|---|---|---|---|",
        ]
        for finding in self.findings:
            trial, proposal = finding.verdict.trial, finding.proposal
            targets = ", ".join(proposal.targets) or "-"
            lines.append(
                f"| {trial.question.name} | {trial.arm} | {trial.run}"
                f" | {finding.cause.value} | {proposal.edit} | {targets}"
                f" | {proposal.rationale} |"
            )
        return "\n".join(lines) + "\n"


def summarize(verdicts: Sequence[values.Verdict], explain: Explain) -> Summary:
    """Classifies the development failures and proposes their fixes.

    Args:
        verdicts: Every verdict of a run; passing and holdout ones
            are ignored.
        explain: Gives a failing verdict's class and the concept
            paths involved.

    Returns:
        The summary.

    Raises:
        groundwork.core.errors.Invalid: explain could not classify a
            failure.
    """
    findings: list[Finding] = []
    for verdict in verdicts:
        if verdict.passed or verdict.trial.question.split != values.Split.DEV:
            continue
        cause, paths = explain(verdict)
        findings.append(
            Finding(
                verdict=verdict,
                cause=cause,
                proposal=proposals.propose(cause, paths),
            )
        )
    return Summary(findings=tuple(findings))

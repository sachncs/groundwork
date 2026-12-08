# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Report: what evolve learned from the development failures.

Evolve learns only from the development split. Holdout verdicts
belong to the deploy gate, so summarize ignores them, along with
every verdict that passed. Each remaining failure is explained by an
injected callable, usually classify.classify over the trial's gold
and trajectory, and paired with the proposal for its class. With a
triage, a model also explains each failure; its note is evidence for
people, flagged when it disagrees with the class or cites a call the
answer never made, and never changes the class reported. The summary
renders as Markdown for the person who writes the fix.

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
from groundwork.evolve import triage as triages

Explain = Callable[[values.Verdict], tuple[classify.Class, Sequence[str]]]


@dataclasses.dataclass(frozen=True, slots=True)
class Finding:
    """One development failure, its class and the proposed edit.

    Attributes:
        verdict: The failing verdict.
        cause: The failure's class.
        proposal: The kind of edit that would fix it.
        note: A model's checked explanation, for people only, when a
            triage ran.
    """

    verdict: values.Verdict
    cause: classify.Class
    proposal: proposals.Proposal
    note: triages.Note | None = None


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
        return "\n".join(lines + self.triage()) + "\n"

    def triage(self) -> list[str]:
        """Renders the triage notes, if any, as a Markdown section.

        Returns:
            The section's lines, or none when no triage ran. The
            class column is the deterministic one; the model's class
            and explanation are evidence for people only.
        """
        notes = [f for f in self.findings if f.note is not None]
        if not notes:
            return []
        counts = triages.explanations(
            [f.note for f in notes if f.note is not None]
        )
        lines = [
            "",
            "## Triage",
            "",
            "A model's explanations, for people only. The class column"
            " is the deterministic one, and the one reported.",
            "",
            f"Flagged: {counts[triages.DISAGREE]} disagree,"
            f" {counts[triages.INVALID]} invalid citations.",
            "",
            "| Question | Arm | Run | Class | Stated | Call | Flags"
            " | Explanation |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for finding in notes:
            note, trial = finding.note, finding.verdict.trial
            if note is None:
                continue
            call = "-" if note.call is None else str(note.call)
            text = note.text.replace("|", "\\|") or "-"
            stated = note.stated or "-"
            flags = ", ".join(note.flags()) or "-"
            lines.append(
                f"| {trial.question.name} | {trial.arm} | {trial.run}"
                f" | {finding.cause.value} | {stated} | {call}"
                f" | {flags} | {text} |"
            )
        return lines


def summarize(
    verdicts: Sequence[values.Verdict],
    explain: Explain,
    triage: triages.Triage | None = None,
) -> Summary:
    """Classifies the development failures and proposes their fixes.

    Args:
        verdicts: Every verdict of a run; passing and holdout ones
            are ignored.
        explain: Gives a failing verdict's class and the concept
            paths involved.
        triage: Asks a model to explain each failure, if given; one
            writer call per failure.

    Returns:
        The summary, each finding with its deterministic class.

    Raises:
        groundwork.core.errors.Invalid: explain could not classify a
            failure.
    """
    findings: list[Finding] = []
    for verdict in verdicts:
        if verdict.passed or verdict.trial.question.split != values.Split.DEV:
            continue
        cause, paths = explain(verdict)
        note = None
        if triage is not None:
            note = triage.explain(verdict, verdict.answer, cause)
        findings.append(
            Finding(
                verdict=verdict,
                cause=cause,
                proposal=proposals.propose(cause, paths),
                note=note,
            )
        )
    return Summary(findings=tuple(findings))

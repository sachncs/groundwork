# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the evolve report over development failures."""

from collections.abc import Sequence

from groundwork.core import values
from groundwork.evolve import classify
from groundwork.evolve import report
from tests.evolve import failure

Class = classify.Class


def explain(verdict: values.Verdict) -> tuple[Class, Sequence[str]]:
    """Classifies a failure by its question's name.

    Args:
        verdict: The failing verdict.

    Returns:
        The class named by the question and the gold tables.
    """
    return Class(verdict.trial.question.name.split("-")[0]), ["sales/orders"]


def test_holdout() -> None:
    """Holdout and passing verdicts never reach evolve."""
    verdicts = [
        failure("join-1"),
        failure("join-2", passed=True),
        failure("metric-1", split=values.Split.HOLDOUT),
        failure("retrieval-1"),
        failure("join-3"),
    ]
    seen: list[str] = []

    def spy(verdict: values.Verdict) -> tuple[Class, Sequence[str]]:
        """Records which verdicts were explained.

        Args:
            verdict: The failing verdict.

        Returns:
            The class and paths explain gives.
        """
        seen.append(verdict.trial.question.name)
        return explain(verdict)

    summary = report.summarize(verdicts, spy)
    assert seen == ["join-1", "retrieval-1", "join-3"]
    assert summary.counts() == {"retrieval": 1, "join": 2}
    assert [finding.proposal.edit for finding in summary.findings] == [
        "link",
        "synonyms",
        "link",
    ]


def test_markdown() -> None:
    """The Markdown lists counts and every failure with its edit."""
    summary = report.summarize([failure("ranking-1")], explain)
    text = summary.markdown()
    assert text.startswith("# Evolve report\n")
    assert "| ranking | 1 |" in text
    assert (
        "| ranking-1 | full | 0 | ranking | description | sales/orders |"
        in text
    )
    agent = report.summarize(
        [failure("agent-1")], lambda verdict: (Class.AGENT, [])
    )
    assert "| agent | none | - |" in agent.markdown()
    empty = report.summarize([failure("x", passed=True)], explain)
    assert empty.markdown() == "# Evolve report\n\nNo development failures.\n"

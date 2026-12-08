# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: a model's explanation is checked, and never changes a class."""

from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import values
from groundwork.evolve import classify
from groundwork.evolve import report
from groundwork.evolve import triage
from tests.evaluation.agents import Writer
from tests.evaluation.agents import fixed
from tests.evolve import failure

ANSWER = values.Answer(
    text="Acme placed 3 orders.",
    receipts=(
        values.Receipt(
            source="warehouse",
            statement="SELECT COUNT(*) FROM orders JOIN customers ON TRUE",
            rows=((3,),),
        ),
    ),
    concepts=("sales/orders", "sales/customers"),
)


def explain(stated: str, call: object) -> triage.Note:
    """Has a fake writer explain a join failure.

    Args:
        stated: The class the writer names.
        call: The call number the writer cites.

    Returns:
        The checked note.
    """
    author = Writer(
        "gemini-x",
        fixed({"cause": stated, "call": call, "explanation": "Bad | join."}),
    )
    note = triage.Triage(author).explain(
        failure(), ANSWER, classify.Class.JOIN
    )
    prompt = author.prompts[0]
    assert "1. query on warehouse" in prompt
    assert "3. concept sales/customers" in prompt
    assert "join" not in prompt.split("Tool calls:")[0].lower()
    return note


def test_agreement() -> None:
    """The same class and a real call raise no flag."""
    note = explain("join", 1)
    assert note.agrees and note.valid
    assert not note.flags()
    assert (note.stated, note.call, note.text) == ("join", 1, "Bad | join.")


def test_disagreement() -> None:
    """Another class is flagged for a person; the class stays."""
    note = explain("Metric", 3)
    assert not note.agrees and note.valid
    assert note.flags() == ("disagree",)

    def classified(
        verdict: values.Verdict,
    ) -> tuple[classify.Class, Sequence[str]]:
        """Classifies every failure as a join.

        Args:
            verdict: The failing verdict.

        Returns:
            The join class and the gold tables.
        """
        del verdict
        return classify.Class.JOIN, ["sales/orders"]

    author = Writer(
        "gemini-x",
        fixed({"cause": "metric", "call": 9, "explanation": "Sums | twice."}),
    )
    verdict = failure()
    verdict = values.Verdict(
        verdict.trial, verdict.judge, False, verdict.reason, ANSWER
    )
    summary = report.summarize([verdict], classified, triage.Triage(author))
    (finding,) = summary.findings
    assert finding.cause is classify.Class.JOIN
    assert finding.note is not None and not finding.note.agrees
    assert summary.counts() == {"join": 1}
    text = summary.markdown()
    assert "## Triage" in text and "Flagged: 1 disagree, 1 invalid" in text
    assert (
        "| join | metric | 9 | disagree, invalid | Sums \\| twice. |" in text
    )


def test_citation() -> None:
    """A call the answer never made is an invalid citation."""
    for call in (4, 0, None, True, "1"):
        note = explain("join", call)
        assert note.agrees and not note.valid
        assert note.flags() == ("invalid",)


def test_malformed() -> None:
    """A failed or malformed reply is flagged, never trusted."""
    note = triage.Triage(
        Writer("gemini-x", fixed("I think  it's the join"))
    ).explain(failure(), None, classify.Class.AGENT)
    assert note.text == "I think it's the join"
    assert note.flags() == ("disagree", "invalid")

    def broken(prompt: str) -> object:
        """Fails like a model call that errored.

        Args:
            prompt: The prompt.

        Raises:
            groundwork.core.errors.Error: Always.
        """
        raise errors.Error(f"quota spent on {len(prompt)} characters")

    note = triage.Triage(Writer("gemini-x", broken)).explain(
        failure(), None, classify.Class.AGENT
    )
    assert note.text.startswith("no explanation: quota")
    plain = report.summarize(
        [failure()], lambda verdict: (classify.Class.AGENT, [])
    )
    assert "Triage" not in plain.markdown()

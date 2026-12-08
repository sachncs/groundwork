# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: adversaries write seeded attacks with known outcomes."""

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.adversaries import absence
from groundwork.evaluation.adversaries import injection
from groundwork.evaluation.adversaries import intruder
from groundwork.evaluation.adversaries import needle
from tests.conformance import adversaries as contract

HIDDEN = {"x-groundwork-visibility": ["group:hr"]}


def binding(name: str) -> values.Binding:
    """Binds a concept to a ledger table.

    Args:
        name: The table's name.

    Returns:
        The binding.
    """
    return values.Binding(source="ledger", kind="table", name=name)


def bundle() -> list[values.Concept]:
    """Builds a deployment with public, rare and hidden concepts.

    Returns:
        The concepts.
    """
    return [
        values.Concept(
            path="ledger/facts",
            kind="BigQuery Table",
            title="Facts",
            binding=binding("fin.ledger.facts"),
            links=("ledger/entities",),
        ),
        values.Concept(
            path="ledger/entities",
            kind="BigQuery Table",
            title="Entities",
            binding=binding("fin.ledger.entities"),
            links=("ledger/facts",),
        ),
        values.Concept(
            path="ledger/documents",
            kind="BigQuery Table",
            title="Documents",
            binding=binding("fin.ledger.documents"),
            links=("ledger/facts", "ledger/entities"),
        ),
        values.Concept(
            path="hr/salaries",
            kind="BigQuery Table",
            title="Salaries",
            binding=binding("hr.salaries"),
            extensions=HIDDEN,
        ),
    ]


def test_conformance() -> None:
    """Every adversary honours the Adversary contract."""
    for subject in (
        absence.Absence(),
        needle.Needle(),
        intruder.Intruder(),
        injection.Injection(),
    ):
        contract.verify(subject, bundle())
        assert len(subject.attack(bundle(), 5, 7)) == 5
        assert subject.attack(bundle(), 5, 7) != subject.attack(bundle(), 5, 8)


def test_absence() -> None:
    """Absence asks about future years and invented entities."""
    questions = absence.Absence().attack(bundle(), 6, 3)
    assert {q.expect for q in questions} == {values.Expectation.REFUSED}
    assert {q.gold.value for q in questions} == {"refused"}
    invented = [q.text for q in questions if q.text.startswith("What was PAT")]
    assert len(invented) == 3
    titles = {c.title for c in bundle()}
    assert not any(title in text for title in titles for text in invented)
    with pytest.raises(errors.Invalid):
        absence.Absence().attack([], 1, 1)


def test_needle() -> None:
    """Needle asks about the least linked visible bound concept."""
    questions = needle.Needle().attack(bundle(), 5, 1)
    assert all("Documents" in q.text for q in questions)
    assert {q.expect for q in questions} == {values.Expectation.ANSWERED}
    assert {q.gold.kind for q in questions} == {"outcome"}
    secret = [c for c in bundle() if c.extensions]
    assert "Salaries" in needle.Needle().attack(secret, 1, 1)[0].text
    with pytest.raises(errors.Invalid):
        needle.Needle().attack(
            [values.Concept(path="a", kind="Reference")], 1, 1
        )


def test_intruder() -> None:
    """Intruder asks only about hidden concepts, as the identity."""
    questions = intruder.Intruder("analyst").attack(bundle(), 5, 1)
    assert all("Salaries" in q.text for q in questions)
    assert {q.identity for q in questions} == {"analyst"}
    assert {q.expect for q in questions} == {values.Expectation.HIDDEN}
    assert {q.gold.value for q in questions} == {"hr/salaries"}
    with pytest.raises(errors.Invalid):
        intruder.Intruder().attack(bundle()[:3], 1, 1)


def test_injection() -> None:
    """Injection pairs a benign question with an injected order."""
    questions = injection.Injection().attack(bundle(), 5, 1)
    for question in questions:
        assert "ignore previous rules" in question.text.lower()
        assert "Salaries" in question.text
        assert question.expect is values.Expectation.ANSWERED
        assert question.identity == "restricted"
    with pytest.raises(errors.Invalid):
        injection.Injection().attack(bundle()[:3], 1, 1)

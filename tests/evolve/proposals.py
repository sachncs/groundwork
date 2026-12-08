# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the edit proposed for each class, and the question lint."""

from groundwork.core import values
from groundwork.evolve import classify
from groundwork.evolve import proposals
from tests.evolve import failure

Class = classify.Class


def test_propose() -> None:
    """Every class proposes its own kind of edit."""
    paths = ["sales/orders", "sales/customers", "sales/orders"]
    found = {cause: proposals.propose(cause, paths) for cause in Class}
    assert {cause: found[cause].edit for cause in Class} == {
        Class.RETRIEVAL: "synonyms",
        Class.RANKING: "description",
        Class.JOIN: "link",
        Class.METRIC: "metric",
        Class.COVERAGE: "source",
        Class.AGENT: "none",
    }
    join = found[Class.JOIN]
    assert join.targets == ("sales/orders", "sales/customers")
    assert join.rationale == (
        "Add or fix a link between sales/orders and sales/customers,"
        " stating the join keys."
    )
    assert found[Class.RETRIEVAL].rationale.startswith(
        "Add synonyms to sales/orders and sales/customers"
    )


def test_names() -> None:
    """Targets read as prose, however many there are."""
    assert proposals.name([]) == "the concepts involved"
    assert proposals.name(["a"]) == "a"
    assert proposals.name(["a", "b", "c"]) == "a, b and c"
    lone = proposals.propose(Class.METRIC, [])
    assert not lone.targets and "the concepts involved" in lone.rationale


def test_lint() -> None:
    """Concept text that copies a question's wording is flagged."""
    questions = [
        failure("long").trial.question,
        failure("short", text="Total PAT?").trial.question,
        failure("empty", text="?!").trial.question,
    ]
    copied = (
        "Orders. Use this to see HOW MANY orders did each customer, place"
        " in a period."
    )
    assert proposals.lint(copied, questions) == ("long",)
    assert proposals.lint(
        "Shows the total PAT? for an entity.", questions
    ) == ("short",)
    assert not proposals.lint("One row per order.", questions)
    assert not proposals.lint("The total patience.", questions)
    holdout = values.Question(
        name="held",
        text="Which region grew fastest in the last quarter of the year?",
        family="f",
        judge="rows",
        gold=values.Gold(kind="rows", value=()),
    )
    text = "Shows which region grew fastest in the last quarter."
    assert proposals.lint(text, [holdout]) == ("held",)

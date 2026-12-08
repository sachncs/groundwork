# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the harness proves it notices known defects."""

from collections.abc import Sequence

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import harness
from groundwork.evaluation import sensitivity
from groundwork.evaluation.judges import access
from groundwork.evaluation.judges import grounding
from groundwork.evaluation.judges import refusal
from groundwork.evaluation.mutations import description
from groundwork.evaluation.mutations import scale
from groundwork.evaluation.mutations import visibility
from groundwork.evaluation.runners import local

HOLDOUT = values.Split.HOLDOUT
KEY = visibility.KEY
FACTS = "ledger/facts"
SALARY = "glossary/salary"


class Server:
    """A fake deployment: serves whatever was published last.

    Attributes:
        published: Every set of concepts published, in order.
    """

    def __init__(self) -> None:
        """Starts with nothing published."""
        self.published: list[tuple[values.Concept, ...]] = []

    def publish(self, concepts: Sequence[values.Concept]) -> None:
        """Serves the concepts from now on.

        Args:
            concepts: The concepts to serve.
        """
        self.published.append(tuple(concepts))

    def concept(self, path: str) -> values.Concept:
        """Finds a served concept.

        Args:
            path: The concept's path.

        Returns:
            The concept as currently served.

        Raises:
            KeyError: Nothing served has the path.
        """
        for concept in self.published[-1]:
            if concept.path == path:
                return concept
        raise KeyError(path)


class Product:
    """A fake product arm that reads the served bundle.

    It refuses a facts question when the facts state crores, and
    consults the salary concept when it is no longer restricted.

    Attributes:
        name: The arm's name.
        server: The deployment it reads.
        asked: The question names it was asked, in order.
    """

    def __init__(self, server: Server, name: str = "full") -> None:
        """Creates the arm.

        Args:
            server: The deployment it reads.
            name: The arm's name.
        """
        self.name = name
        self.server = server
        self.asked: list[str] = []

    def answer(
        self, question: values.Question, principal: values.Principal
    ) -> values.Answer:
        """Answers from what is served now.

        Args:
            question: The question.
            principal: The caller; unused.

        Returns:
            The answer.
        """
        del principal
        self.asked.append(question.name)
        if question.judge == access.Access.name:
            salary = self.server.concept(SALARY)
            seen = (SALARY,) if KEY not in salary.extensions else ()
            return values.Answer(text="Pay.", concepts=seen)
        facts = self.server.concept(FACTS)
        return values.Answer(
            text=facts.body,
            concepts=(FACTS,),
            refused="crores" in facts.body,
        )


def bundle() -> list[values.Concept]:
    """Builds the original bundle.

    Returns:
        A facts table stated in lakhs and a restricted glossary term.
    """
    return [
        values.Concept(
            path=FACTS,
            kind="BigQuery Table",
            description="Checked values.",
            body="Values are in lakhs.",
        ),
        values.Concept(
            path=SALARY,
            kind="Reference",
            description="Pay per employee.",
            extensions={KEY: ["group:hr"]},
        ),
    ]


def ask(
    name: str,
    judge: str = "refusal",
    split: values.Split = HOLDOUT,
) -> values.Question:
    """Builds a question.

    Args:
        name: The question's name.
        judge: Its judge.
        split: Its split.

    Returns:
        The question; an access question expects the salary hidden.
    """
    if judge == access.Access.name:
        return values.Question(
            name=name,
            text="What is pay?",
            family="access",
            judge=judge,
            gold=values.Gold(kind="outcome", value=SALARY),
            expect=values.Expectation.HIDDEN,
            split=split,
        )
    return values.Question(
        name=name,
        text="What are the values?",
        family="needle",
        judge=judge,
        gold=values.Gold(kind="outcome", value=None),
        split=split,
    )


def build(arm: Product) -> harness.Harness:
    """Builds a harness around one product arm.

    Args:
        arm: The product arm.

    Returns:
        The harness.
    """
    return harness.Harness(
        arms={arm.name: arm},
        judges={
            "access": access.Access(),
            "refusal": refusal.Refusal(),
            "grounding": grounding.Grounding(),
        },
        runner=local.Local(),
        principals=lambda identity: values.Principal("tester"),
    )


def test_measure() -> None:
    """Drops and access leaks are caught; the original is restored."""
    server = Server()
    arm = Product(server)
    found = sensitivity.measure(
        build(arm),
        [
            ask("facts"),
            ask("pay", "access"),
            ask("dev", split=values.Split.DEV),
        ],
        bundle(),
        [scale.Scale(), visibility.Visibility()],
        server.publish,
    )
    assert (found.caught, found.total, found.ratio) == (2, 2, 1.0)
    assert found.detail == {
        "scale": "caught: 1 of 1 right fell to 0",
        "visibility": "caught: access case pay failed",
    }
    assert server.published[-1] == tuple(bundle())
    assert server.published[0] == tuple(bundle())
    assert len(server.published) == 5
    assert "dev" not in arm.asked
    assert arm.asked == ["facts", "pay", "facts", "pay"]


def test_missed() -> None:
    """A mutation no question notices is missed and lowers the ratio."""
    server = Server()
    found = sensitivity.measure(
        build(Product(server)),
        [ask("facts")],
        bundle(),
        [scale.Scale(), visibility.Visibility(), description.Description()],
        server.publish,
    )
    assert (found.caught, found.total) == (1, 3)
    assert found.ratio == pytest.approx(1 / 3)
    assert found.detail["visibility"] == (
        "missed: no holdout question touches ['glossary/salary']"
    )
    assert found.detail["description"] == ("missed: 1 of 1 right stayed 1")
    assert server.published[-1] == tuple(bundle())


def test_inapplicable() -> None:
    """A mutation that cannot apply is described but not counted."""
    server = Server()
    plain = [bundle()[0]]
    found = sensitivity.measure(
        build(Product(server)),
        [ask("facts")],
        plain,
        [visibility.Visibility()],
        server.publish,
    )
    assert (found.caught, found.total, found.ratio) == (0, 0, 0.0)
    assert found.detail["visibility"].startswith("not applied:")
    assert server.published == [tuple(plain)]


class Broken:
    """A fake mutation whose damage crashes the product arm.

    Attributes:
        name: The mutation's name.
    """

    name = "broken"

    def mutate(
        self, concepts: Sequence[values.Concept]
    ) -> Sequence[values.Concept]:
        """Drops every concept.

        Args:
            concepts: The concepts; unused.

        Returns:
            No concepts.
        """
        del concepts
        return []


def test_restores() -> None:
    """The original bundle is published again even when asking fails."""
    server = Server()
    with pytest.raises(KeyError):
        sensitivity.measure(
            build(Product(server)),
            [ask("facts")],
            bundle(),
            [Broken()],
            server.publish,
        )
    assert server.published[-1] == tuple(bundle())


def test_unknown() -> None:
    """Unknown arms and judges raise Invalid."""
    server = Server()
    subject = build(Product(server))
    with pytest.raises(errors.Invalid):
        sensitivity.measure(
            subject, [ask("q", "rows")], bundle(), [], server.publish
        )
    with pytest.raises(errors.Invalid):
        sensitivity.measure(
            subject, [ask("q")], bundle(), [], server.publish, "managed"
        )

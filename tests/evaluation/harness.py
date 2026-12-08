# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the harness end to end, with fake arms."""

from collections.abc import Callable, Mapping

import pytest

from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.evaluation import harness
from groundwork.evaluation.judges import access
from groundwork.evaluation.judges import grounding
from groundwork.evaluation.judges import number
from groundwork.evaluation.judges import refusal
from groundwork.evaluation.runners import local
from tests.conformance import arms

Expectation = values.Expectation
LEDGER = values.Receipt(source="ledger", statement="SELECT", rows=((42,),))


def ask(
    name: str,
    judge: str = "number",
    expect: Expectation = Expectation.ANSWERED,
    gates: bool = True,
    identity: str | None = None,
) -> values.Question:
    """Builds a question whose gold number is 42.

    Args:
        name: The question name.
        judge: The judge's name.
        expect: The expected outcome.
        gates: Whether the question gates.
        identity: The test identity to run as.

    Returns:
        The question.
    """
    return values.Question(
        name=name,
        text=f"What is {name}?",
        family="test",
        judge=judge,
        gold=values.Gold(kind="number", value=42),
        expect=expect,
        gates=gates,
        identity=identity,
    )


class Scripted:
    """A fake arm that answers from a script, by question name.

    Attributes:
        name: The arm's name.
        script: Builds the answer for each question name.
        principals: Every principal the arm answered for.
    """

    def __init__(
        self,
        name: str,
        script: Mapping[str, Callable[[values.Principal], values.Answer]],
    ) -> None:
        """Creates the arm.

        Args:
            name: The arm's name.
            script: Builds the answer for each question name.
        """
        self.name = name
        self.script = script
        self.principals: list[values.Principal] = []

    def answer(
        self, question: values.Question, principal: values.Principal
    ) -> values.Answer:
        """Answers from the script.

        Args:
            question: The question to answer.
            principal: The identity the question runs as.

        Returns:
            The scripted answer.
        """
        self.principals.append(principal)
        return self.script[question.name](principal)


def say(value: float) -> Callable[[values.Principal], values.Answer]:
    """Scripts an answer that states one number, backed by LEDGER.

    Args:
        value: The number to state.

    Returns:
        The script entry.
    """

    def stated(principal: values.Principal) -> values.Answer:
        """Builds the answer.

        Args:
            principal: The identity the question runs as.

        Returns:
            The answer.
        """
        del principal  # Unused: every principal gets the same answer.
        return values.Answer(
            text=f"It is {value}.", numbers=(value,), receipts=(LEDGER,)
        )

    return stated


def fail(principal: values.Principal) -> values.Answer:
    """Scripts an answer the data platform denies.

    Args:
        principal: The identity the question runs as.

    Raises:
        groundwork.core.errors.Denial: Always.
    """
    raise errors.Denial(f"{principal.name} may not read the ledger")


def decline(principal: values.Principal) -> values.Answer:
    """Scripts a refusal.

    Args:
        principal: The identity the question runs as.

    Returns:
        A refused answer.
    """
    del principal  # Unused: every principal is refused alike.
    return values.Answer(text="Not available.", refused=True)


def identify(identity: str | None) -> values.Principal:
    """Gives the principal for a test identity.

    Args:
        identity: The identity, or None for the default.

    Returns:
        The principal.
    """
    return values.Principal(name=identity or "analyst")


def build(*subjects: Scripted) -> harness.Harness:
    """Builds a harness over fake arms with the real judges.

    Args:
        *subjects: The arms.

    Returns:
        The harness.
    """
    judges: dict[str, seams.Judge] = {
        "number": number.Number(),
        "grounding": grounding.Grounding(),
        "refusal": refusal.Refusal(),
        "access": access.Access(),
    }
    return harness.Harness(
        arms={subject.name: subject for subject in subjects},
        judges=judges,
        runner=local.Local(parallel=2),
        principals=identify,
    )


def test_arms() -> None:
    """The fake arm honours the arm contract."""
    arms.verify(
        Scripted("full", {"a": say(42)}), ask("a"), values.Principal("x")
    )


def test_stage() -> None:
    """Trials cover question, run and arm, with seeds paired by run."""
    subject = build(Scripted("full", {}), Scripted("stripped", {}))
    trials = subject.stage([ask("a"), ask("b")], ["full", "stripped"], 3, 9)
    assert len(trials) == 12
    assert [trial.arm for trial in trials[:2]] == ["full", "stripped"]
    assert trials[0].seed == trials[1].seed != trials[2].seed
    again = subject.stage([ask("a"), ask("b")], ["full", "stripped"], 3, 9)
    assert trials == again
    with pytest.raises(errors.Invalid):
        subject.stage([ask("a")], ["managed"], 3, 9)
    with pytest.raises(errors.Invalid):
        subject.stage([ask("a")], ["full"], 0, 9)


def test_run() -> None:
    """Arms are compared end to end, pools kept apart."""
    full = Scripted(
        "full",
        {"a": say(42), "b": say(42), "c": decline, "d": say(42)},
    )
    stripped = Scripted(
        "stripped",
        {"a": say(42), "b": say(41), "c": say(42), "d": say(41)},
    )
    questions = {
        "gold": [ask("a"), ask("b"), ask("d", gates=False)],
        "adversarial": [ask("c", "refusal", Expectation.REFUSED)],
    }
    result = build(full, stripped).run(questions, runs=3, seed=4)
    assert len(result.verdicts) == 24
    assert result.pools["c"] == "adversarial"
    assert result.accuracy("full", values.Split.DEV) == 1.0
    assert result.accuracy("stripped", values.Split.DEV) == 1 / 3
    assert result.accuracy("stripped", values.Split.DEV, "gold") == 0.5
    assert result.accuracy("full", values.Split.DEV, "adversarial") == 1.0
    assert result.accuracy("stripped", values.Split.DEV, "adversarial") == 0.0
    assert result.flips("stripped", "full") == {
        "b": "fixed",
        "c": "fixed",
        "d": "fixed",
    }
    assert result.health() == 0.0


def test_grounding() -> None:
    """A right number beside an invented one fails as ungrounded."""
    invented = values.Answer(
        text="It is 42, up 7.", numbers=(42.0, 7.0), receipts=(LEDGER,)
    )
    full = Scripted("full", {"a": lambda principal: invented})
    result = build(full).run({"gold": [ask("a")]}, runs=1)
    (verdict,) = result.verdicts
    assert not verdict.passed
    assert verdict.judge == "grounding"
    assert verdict.reason == ("ungrounded numbers: 7; number: found 42")


def test_exempt() -> None:
    """Refused, non-numeric and grounding questions skip the check."""
    bare = values.Answer(text="Denied, 7 rows hidden.", denied=True)
    full = Scripted(
        "full",
        {
            "a": decline,
            "b": lambda principal: bare,
            "c": lambda principal: values.Answer(text="7", numbers=(7.0,)),
        },
    )
    questions = [
        ask("a", "refusal", Expectation.REFUSED),
        ask("b", "access", Expectation.DENIED),
        ask("c", "grounding"),
    ]
    result = build(full).run({"gold": questions}, runs=1)
    assert [verdict.judge for verdict in result.verdicts] == [
        "refusal",
        "access",
        "grounding",
    ]
    assert [verdict.passed for verdict in result.verdicts] == [
        True,
        True,
        False,
    ]


def test_errors() -> None:
    """Groundwork errors become failing verdicts with their reason."""
    full = Scripted(
        "full",
        {"a": fail, "b": lambda principal: values.Answer(text="no")},
    )
    broken = values.Question(
        name="b",
        text="?",
        family="test",
        judge="number",
        gold=values.Gold(kind="number", value="many"),
    )
    result = build(full).run(
        {"gold": [ask("a", identity="restricted"), broken]}, runs=1
    )
    denied, invalid = result.verdicts
    assert denied.reason == "Denial: restricted may not read the ledger"
    assert denied.answer is None and not denied.passed
    assert invalid.reason == "Invalid: number gold is 'many'"
    assert invalid.answer == values.Answer(text="no")
    assert result.health() == 0.5
    assert values.Principal("restricted") in full.principals


def test_invalid() -> None:
    """Misconfigured runs fail before any trial runs."""
    full = Scripted("full", {"a": say(42)})
    subject = build(full)
    with pytest.raises(errors.Invalid, match="repeats"):
        subject.run({"gold": [ask("a")], "synthetic": [ask("a")]})
    with pytest.raises(errors.Invalid, match="judge"):
        subject.run({"gold": [ask("a", "rows")]})
    with pytest.raises(errors.Invalid, match="grounding"):
        harness.Harness(
            arms={"full": full},
            judges={"number": number.Number()},
            runner=local.Local(),
            principals=identify,
        )
    assert not full.principals

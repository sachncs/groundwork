# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: dual gold is admitted only when two solvers agree."""

from collections.abc import Callable, Mapping

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import audits
from groundwork.evaluation.agents import synthesis
from groundwork.evaluation.families import generator
from groundwork.evaluation.families import universe
from tests.evaluation.agents import Source
from tests.evaluation.agents import Writer
from tests.evaluation.agents import fixed

BREAKDOWN = "How many orders are there in each status?"
OVERALL = "How many orders are there?"
DRAFTED = {"questions": [{"text": BREAKDOWN, "total": OVERALL}]}
FIRST = {
    BREAKDOWN: "SELECT status, COUNT(*) AS n FROM t GROUP BY status",
    OVERALL: "SELECT COUNT(*) AS n FROM t",
}
SECOND = {
    BREAKDOWN: "SELECT COUNT(1) AS orders, status FROM t GROUP BY 2",
    OVERALL: "SELECT COUNT(1) FROM t",
}
RESULTS: dict[str, tuple[tuple[object, ...], ...]] = {
    FIRST[BREAKDOWN]: (("shipped", 6), ("returned", 4)),
    SECOND[BREAKDOWN]: ((4, "returned"), (6.0, "shipped")),
    FIRST[OVERALL]: ((10,),),
    SECOND[OVERALL]: ((10,),),
}


def solving(sql: Mapping[str, str]) -> Callable[[str], object]:
    """Gives a reply function that writes SQL for each question.

    Args:
        sql: The statement for each question's text.

    Returns:
        The function.
    """

    def reply(prompt: str) -> object:
        """Writes the statement for the prompt's question.

        Args:
            prompt: The solver's prompt.

        Returns:
            The JSON reply.
        """
        question = prompt.split("Question: ")[1].splitlines()[0]
        return {"sql": sql[question]}

    return reply


def dual(
    second: Mapping[str, str] | None = None,
    results: Mapping[str, tuple[tuple[object, ...], ...]] | None = None,
    drafted: object = None,
    limits: values.Limits = values.Limits(),
) -> tuple[synthesis.Dual, Source]:
    """Builds a synthesis over fake writers and a fake source.

    Args:
        second: The second solver's statements; SECOND by default.
        results: The source's rows by statement.
        drafted: The synthesizer's reply.
        limits: The caps.

    Returns:
        The synthesis and its source.
    """
    source = Source(RESULTS if results is None else results)
    made = synthesis.Dual(
        synthesizer=synthesis.Synthesizer(
            Writer("gemini-x", fixed(DRAFTED if drafted is None else drafted))
        ),
        solvers=(
            synthesis.Solver(Writer("gemini-x", solving(FIRST))),
            synthesis.Solver(Writer("claude-x", solving(second or SECOND))),
        ),
        source=source,
        dataset="public.retail",
        credentials="worker",
        limits=limits,
    )
    return made, source


def test_agreement() -> None:
    """Equal row sets are admitted with the terms the relations read."""
    made, source = dual()
    outcome = made.questions(3)
    assert not outcome.disputes
    (solved,) = outcome.admitted
    assert solved.text == BREAKDOWN
    assert solved.rows == (("shipped", 6), ("returned", 4))
    assert solved.terms == {"total": 10.0, "part1": 6.0, "part2": 4.0}
    assert len(solved.statements) == 4
    assert {seen for seen, _ in source.seen} == {"worker"}
    author = made.synthesizer.writer
    assert isinstance(author, Writer)
    prompt = author.prompts[0]
    assert "public.retail.orders" in prompt and "status STRING" in prompt
    assert "email" not in prompt and "secrets" not in prompt
    assert "public.other" not in prompt


def test_disagreement() -> None:
    """Different row sets drop the question and record why."""
    other = dict(SECOND, **{BREAKDOWN: "SELECT 'shipped', 7"})
    results = dict(RESULTS, **{"SELECT 'shipped', 7": (("shipped", 7),)})
    made, _ = dual(other, results)
    outcome = made.questions(1)
    assert not outcome.admitted
    (dispute,) = outcome.disputes
    assert dispute.text == BREAKDOWN
    assert "disagree" in dispute.reason


def test_same() -> None:
    """Two solvers on the same model are refused."""
    made, source = dual()
    twin = synthesis.Solver(Writer("gemini-x", solving(SECOND)))
    with pytest.raises(errors.Invalid):
        synthesis.Dual(
            made.synthesizer, (made.solvers[0], twin), source, "public.retail"
        )
    with pytest.raises(errors.Invalid):
        synthesis.Dual(
            made.synthesizer, made.solvers[:1], source, "public.retail"
        )


def test_breach() -> None:
    """A statement that writes is refused by the source and recorded."""
    writes = dict(SECOND, **{BREAKDOWN: "DELETE FROM t WHERE TRUE"})
    made, source = dual(writes)
    outcome = made.questions(1)
    assert not outcome.admitted
    assert outcome.disputes[0].reason.startswith("Breach:")
    assert "DELETE FROM t WHERE TRUE" in source.statements


def test_disputes() -> None:
    """A capped result, a bad total or a bad draft is recorded."""
    made, _ = dual(limits=values.Limits(rows=2))
    assert "row cap" in made.questions(1).disputes[0].reason
    results = dict(RESULTS, **{FIRST[OVERALL]: ((10, 1),)})
    results[SECOND[OVERALL]] = ((10, 1),)
    made, _ = dual(results=results)
    assert "one number" in made.questions(1).disputes[0].reason
    made, _ = dual(drafted={"questions": [{"total": "?"}]})
    assert made.questions(1).disputes[0].reason.startswith("malformed")
    made, _ = dual(drafted={"questions": "none"})
    assert made.questions(1).disputes[0].reason.startswith("malformed")
    silent = dict(SECOND, **{BREAKDOWN: ""})
    made, _ = dual(silent)
    assert "wrote no SQL" in made.questions(1).disputes[0].reason


def test_breakdown() -> None:
    """Without a total, or with rows of many numbers, terms shrink."""
    made, _ = dual(drafted={"questions": [{"text": BREAKDOWN}]})
    assert made.questions(1).admitted[0].terms == {}
    assert synthesis.terms([("a", 1, 2)], 3.0) == {"total": 3.0}
    assert synthesis.cell(None) is None
    assert synthesis.cell(values.Split.DEV) == "Split.DEV"
    assert synthesis.same([(True, None)], [(None, True)])
    assert not synthesis.same([(1,)], [("1",)])


def test_generator() -> None:
    """The retail family is worded by synthesis, never gating alone."""
    retail = generator.Family(
        name="retail",
        template="{question}",
        judge="rows",
        oracle="dual",
        universe="retail",
        gates=False,
    )
    made, _ = dual()
    world = universe.Universe(decoys=0)
    found = generator.Generator(world, [retail], dual=made).generate(7, 2)
    (question,) = found.questions
    assert question.name == "retail-7-0" and question.text == BREAKDOWN
    assert question.gold.oracle == "dual" and not question.gates
    assert question.gold.value == [["shipped", 6], ["returned", 4]]
    assert audits.audit(found.questions, {})["retail"].relations
    assert not found.disputes

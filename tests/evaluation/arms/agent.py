# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: reading a transcript into an answer."""

from groundwork.core import values
from groundwork.evaluation.arms import agent
from tests.evaluation.arms import CALLS
from tests.evaluation.arms import QUESTION
from tests.evaluation.arms import Scripted


def test_receipts() -> None:
    """Query results become receipts with rows, statement and job."""
    answer = agent.parse(agent.Transcript("There were 42 orders.", CALLS))
    [receipt] = answer.receipts
    assert receipt == values.Receipt(
        source="warehouse",
        statement="SELECT COUNT(*) AS n FROM sales.orders",
        job="job-1",
        bytes=2048,
        columns=("n",),
        rows=((42,),),
    )
    assert answer.statement == receipt.statement
    assert answer.numbers == (42.0,)
    assert answer.concepts == ("sales/orders", "sales/customers")
    assert not answer.refused and not answer.denied


def test_metric() -> None:
    """A metric yields its nested receipt and an attester receipt."""
    call = agent.Call(
        name="metric",
        arguments={"id": "metrics/pat", "params": {"entity": "X"}},
        result={
            "rows": [[5, "X"]],
            "columns": ["pat", "entity"],
            "receipt": {"statement": "SELECT pat", "job": "j9", "bytes": "7"},
            "attestation": {"passed": True},
        },
    )
    answer = agent.parse(agent.Transcript("PAT was 5.", (call,)))
    metric, attester = answer.receipts
    assert metric.source == "metric"
    assert (metric.statement, metric.job, metric.bytes) == (
        "SELECT pat",
        "j9",
        7,
    )
    assert metric.rows == ((5, "X"),)
    assert attester == values.Receipt(
        source="attester", statement="metrics/pat entity=X", rows=((True,),)
    )
    plain = agent.Call(name="metric", arguments={"id": "metrics/pat"})
    bare = agent.receipts([plain])[0]
    assert bare.statement == "metrics/pat" and bare.job is None
    failing = agent.Call(
        name="metric", arguments={"id": "m"}, result={"attestation": False}
    )
    assert agent.receipts([failing])[1].rows == ((False,),)


def test_rows() -> None:
    """Rows may be lists, mappings or lone values."""
    columns, rows = agent.table({"rows": [{"a": 1, "b": 2}, {"b": 3}]})
    assert columns == ("a", "b") and rows == ((1, 2), (None, 3))
    assert agent.table({"rows": [7, (1, 2)]}) == ((), ((7,), (1, 2)))
    assert agent.table({"rows": "nope"}) == ((), ())
    assert agent.count(True) == 0 and agent.count(3.9) == 3
    assert agent.count("12") == 12 and agent.count("x") == 0


def test_refusal() -> None:
    """A declining reply is refused, whatever its case or quotes."""
    for text in (
        "Not available from these sources.",
        "I can’t answer that from the bundle.",
        "Sorry, I am UNABLE TO ANSWER.",
    ):
        assert agent.parse(agent.Transcript(text)).refused
    assert not agent.parse(agent.Transcript("It was 5.")).refused
    custom = agent.Agent(Scripted(agent.Transcript("Nope.")), ("nope",))
    assert custom.answer(QUESTION, "http://mcp", "t").refused


def test_denial() -> None:
    """A tool's denial marks the answer denied and adds no receipt."""
    for result in (
        {"error": "Denial: bigquery.tables.getData"},
        {"error": "403 Forbidden"},
        {"denied": True},
    ):
        call = agent.Call(
            name="query",
            arguments={"source": "warehouse", "statement": "SELECT 1"},
            result=result,
        )
        answer = agent.parse(agent.Transcript("Access was denied.", (call,)))
        assert answer.denied
        assert not answer.receipts and answer.statement is None
    broken = agent.Call(name="query", result={"error": "syntax error"})
    assert not agent.parse(agent.Transcript("", (broken,))).denied


def test_concepts() -> None:
    """Only concepts the server actually returned count as consulted."""
    calls = (
        agent.Call(
            name="concept",
            arguments={"id": "hr/salaries"},
            result={"error": "not found"},
        ),
        agent.Call(name="concept", arguments={"path": "sales/orders"}),
        agent.Call(name="concept"),
        agent.Call(name="search", result={"result": ["a", {"id": "b"}, {}]}),
        agent.Call(name="search", result={"text": "no hits"}),
        agent.Call(name="related", result={"hits": ["ignored"]}),
    )
    assert agent.concepts(calls) == ("sales/orders", "a", "b")


def test_answer() -> None:
    """The agent hands on the question, scenario, endpoint and token."""
    scenario = values.Scenario(opening="PAT?", intent="consolidated")
    question = values.Question(
        name="q",
        text="PAT?",
        family="f",
        judge="number",
        gold=values.Gold(kind="number", value=1),
        scenario=scenario,
    )
    fake = Scripted(agent.Transcript("It was 1."))
    answer = agent.Agent(fake).answer(question, "http://mcp", "secret")
    assert answer.numbers == (1.0,)
    assert fake.seen == [("PAT?", scenario, "http://mcp", "secret")]

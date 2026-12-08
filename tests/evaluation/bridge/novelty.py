# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: telling novel held-out questions from near copies."""

from groundwork.core import errors
from groundwork.core import lineage
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import novelty
from tests.evaluation import bridge

CATALOG = {
    "customers": ["id", "name", "status", "region"],
    "orders": ["id", "customer", "amount", "state", "placed"],
}


def records(split: str) -> list[corpus.Record]:
    """Reads the shop corpus's questions of one split, revealed.

    Args:
        split: "history" or "test".

    Returns:
        The questions.
    """
    return [
        corpus.Record(name, "shop", question, split, sql, evidence)
        for name, question, sql, evidence, kind in bridge.QUESTIONS
        if kind == split
    ]


def measured() -> dict[str, novelty.Overlap]:
    """Compares every traceable held-out question with the history.

    Returns:
        Each question's overlap, by id.
    """
    pasts = novelty.trace(records("history"), CATALOG, "sqlite")
    found = {}
    for record in records("test"):
        try:
            traced = lineage.trace(record.sql, CATALOG, "sqlite")
        except errors.Invalid:
            continue
        found[record.name] = novelty.measure(
            traced, record.question, pasts, "sqlite"
        )
    return found


def test_measure() -> None:
    """Shared predicates or columns make a question near; else novel."""
    found = measured()
    assert found["t1"].shared and found["t1"].near == ("h1", "h2", "h3")
    assert not found["t1"].novel()
    assert found["t2"].novel() and not found["t2"].shared
    assert found["t2"].columns < novelty.THRESHOLD
    assert found["t5"].columns == 0.5 and found["t5"].near == ("h2",)
    assert 0 < found["t1"].words < 1


def test_signature() -> None:
    """Joins and bare columns derive nothing; the rest is normalised."""
    traced = lineage.trace(
        "SELECT c.name, SUM(o.amount) * 2, COUNT(*) FROM orders AS o"
        " JOIN customers AS c ON o.customer = c.id"
        " WHERE (c.status = 1) AND c.id = o.customer",
        CATALOG,
        "sqlite",
    )
    assert novelty.signature(traced, "sqlite") == frozenset(
        {"customers.status = 1", "sum(orders.amount) * 2"}
    )


def test_normalize() -> None:
    """Casts, brackets and side order do not matter; nonsense stays."""
    assert novelty.normalize("(1 = t.a)", "sqlite") == "t.a = 1"
    assert novelty.normalize("t.a <> t.b", "sqlite") == "t.a <> t.b"
    assert novelty.normalize("t.b = t.a", "sqlite") == "t.a = t.b"
    assert novelty.normalize("CAST(CAST(t.a AS INT) AS TEXT)", "sqlite") == (
        "t.a"
    )
    assert novelty.normalize("1 +", "sqlite") == "1 +"
    assert novelty.node("1, 2", "sqlite") is None


def test_trace() -> None:
    """Past SQL that does not trace is left out."""
    broken = corpus.Record("x", "shop", "?", "history", "SELECT nope FROM t")
    assert not novelty.trace([broken], CATALOG, "sqlite")
    assert novelty.jaccard(frozenset(), frozenset()) == 0.0
    assert novelty.words("Who's 1st?") == frozenset({"who", "s", "1st"})

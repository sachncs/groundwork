# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: running a model's SQL and comparing it with the gold rows."""

import pathlib
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.core import errors
from groundwork.evaluation.bridge import execution
from tests.evaluation import bridge

LOOP = (
    "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c)"
    " SELECT COUNT(*) FROM c"
)


@pytest.fixture(name="shop")
def fixture() -> Iterator[pathlib.Path]:
    """Writes the tiny shop corpus.

    Yields:
        Its database file.
    """
    with tempfile.TemporaryDirectory() as root:
        folder = bridge.make(pathlib.Path(root))
        yield folder / "databases" / "shop" / "shop.sqlite"


def test_extract() -> None:
    """The query is taken from a fence, or else the whole reply."""
    assert execution.extract("SELECT 1;") == "SELECT 1"
    assert execution.extract("Here:\n```\nSELECT 2\n```\nDone.") == "SELECT 2"
    assert execution.extract("```sqlite\nSELECT 3;;\n```") == "SELECT 3"
    assert not execution.extract("  ")


def test_ordered() -> None:
    """Only a top-level ORDER BY makes order count."""
    assert execution.ordered("SELECT a FROM t ORDER BY a DESC LIMIT 1")
    assert execution.ordered(
        "SELECT a FROM t UNION SELECT b FROM u ORDER BY 1"
    )
    assert not execution.ordered("SELECT a FROM (SELECT a FROM t ORDER BY a)")
    assert not execution.ordered("SELECT a FROM t")
    assert not execution.ordered("SELECT FROM WHERE")


def test_match() -> None:
    """Rows match as a multiset, numbers within the tolerance."""
    gold = [(1, "a"), (2.5, None), (1, "a")]
    assert execution.match(
        gold, [(2.5000001, None), (1.0, "a"), (1, "a")], False
    )
    assert not execution.match(gold, [(2.5, None), (1, "a"), (2, "a")], False)
    assert not execution.match(gold, [(2.5, None), (1, "a")], False)
    assert not execution.match(gold, [(1, "a"), (2.5,), (1, "a")], False)
    assert not execution.match([(2.5,)], [(2.6,)], False)
    assert not execution.match([(1,)], [("1",)], False)
    assert not execution.match([(True,)], [(1.5,)], False)
    assert execution.match([(0.0,)], [(0,)], False)
    assert execution.match([(b"x",), (None,)], [(None,), (b"x",)], False)


def test_order() -> None:
    """With order counting, a reordered result is wrong."""
    gold = [(1,), (2,)]
    assert execution.match(gold, [(2,), (1,)], sort=False)
    assert not execution.match(gold, [(2,), (1,)], sort=True)
    assert execution.match(gold, [(1.0,), (2,)], sort=True)


def test_attempt(shop: pathlib.Path) -> None:
    """A reply is run read-only and ruled on, with its failures named.

    Args:
        shop: The shop database.
    """
    gold = [(2,)]
    sql = "SELECT COUNT(*) FROM customers WHERE status = 1"
    found = execution.attempt(shop, f"```sql\n{sql};\n```", gold, False)
    assert found == execution.Attempt(sql, execution.CORRECT)
    wrong = execution.attempt(
        shop, "SELECT COUNT(*) FROM customers", gold, False
    )
    assert wrong.outcome == execution.WRONG
    broken = execution.attempt(shop, "SELECT nope FROM customers", gold, False)
    assert broken.outcome == execution.ERROR
    assert "nope" in broken.detail
    empty = execution.attempt(shop, "```\n```", gold, False)
    assert empty.outcome == execution.ERROR
    write = execution.attempt(shop, "DELETE FROM customers", gold, False)
    assert write.outcome == execution.ERROR
    assert execution.execute(shop, sql) == ((2,),)


def test_timeout(shop: pathlib.Path) -> None:
    """A query that runs past the deadline is a timeout, not an error.

    Args:
        shop: The shop database.
    """
    found = execution.attempt(shop, LOOP, [(1,)], False, deadline=0.2)
    assert found.outcome == execution.TIMEOUT
    with pytest.raises(errors.Error):
        execution.execute(shop, LOOP, deadline=0.2)

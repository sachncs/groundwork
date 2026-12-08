# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: running, tracing and shaping held-out gold SQL."""

import dataclasses
import pathlib
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.build import builder
from groundwork.core import errors
from groundwork.core import lineage
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import gold
from groundwork.sources import sqlite
from tests.evaluation import bridge

CATALOG = {
    "customers": ["id", "name", "status", "region"],
    "orders": ["id", "customer", "amount", "state", "placed"],
}


@pytest.fixture(name="shop")
def fixture() -> Iterator[tuple[corpus.Corpus, sqlite.Sqlite]]:
    """Writes the tiny shop corpus and opens its database.

    Yields:
        The corpus and its shop database.
    """
    with tempfile.TemporaryDirectory() as root:
        found = corpus.Corpus(bridge.make(pathlib.Path(root)))
        yield found, sqlite.Sqlite("shop", found.file("shop"))


def shaped(sql: str) -> str:
    """Names the shape of one statement over the shop.

    Args:
        sql: The statement.

    Returns:
        Its shape.
    """
    return gold.shape(lineage.trace(sql, CATALOG, "sqlite"))


def test_shape() -> None:
    """Each part of a statement names its shape; several make multi."""
    assert shaped("SELECT name FROM customers") == "single"
    assert shaped("SELECT amount * 2 FROM orders") == "expression"
    assert shaped("SELECT UPPER(name) FROM customers") == "expression"
    assert shaped("SELECT name FROM customers WHERE status = 1") == "filter"
    assert shaped("SELECT COUNT(*) FROM customers") == "aggregate"
    assert shaped("SELECT region FROM customers GROUP BY region") == (
        "aggregate"
    )
    assert (
        shaped(
            "SELECT c.name, o.amount FROM orders AS o"
            " JOIN customers AS c ON o.customer = c.id"
        )
        == "join"
    )
    assert shaped("SELECT SUM(amount) FROM orders WHERE state = 'D'") == (
        "multi"
    )
    assert gold.tree("1 +", "sqlite") is None


def test_wanted() -> None:
    """A statement that reads no column wants its tables."""
    counted = lineage.trace("SELECT COUNT(*) FROM orders", CATALOG, "sqlite")
    assert gold.wanted(counted) == frozenset({"orders.*"})


def test_settle(shop: tuple[corpus.Corpus, sqlite.Sqlite]) -> None:
    """Sound questions are traced; failing or empty ones are noisy.

    Args:
        shop: The corpus and its database.
    """
    found, source = shop
    tables = builder.catalog(source.survey())
    bridges = found.bridges("shop")
    with pytest.raises(errors.Invalid):
        gold.settle(found.asked("shop")[0], source, tables, bridges)
    revealed = [
        corpus.record(
            {
                "id": name,
                "database": "shop",
                "question": question,
                "sql": sql,
                "split": split,
            },
            name,
            reveal=True,
        )
        for name, question, sql, _, split in bridge.QUESTIONS
        if split == "test"
    ]
    settled = {
        record.name: gold.settle(record, source, tables, bridges)
        for record in revealed
    }
    first = settled["t1"]
    assert first.noise == "" and first.shape == "multi"
    assert first.found.tables == ("customers", "orders")
    assert [link.concept for link in first.bridges] == ["active customers"]
    assert settled["t2"].shape == "multi" and not settled["t2"].bridges
    assert settled["t3"].noise == "empty" and settled["t3"].digest
    assert settled["t4"].noise == "error" and settled["t4"].detail
    assert settled["t5"].shape == "filter"
    assert settled["t1"].digest != settled["t5"].digest


def test_untraced(shop: tuple[corpus.Corpus, sqlite.Sqlite]) -> None:
    """SQL that runs but cannot be traced is noisy too.

    Args:
        shop: The corpus and its database.
    """
    _, source = shop
    record = corpus.Record(
        "x", "shop", "?", "test", "SELECT name FROM customers"
    )
    settled = gold.settle(record, source, {"orders": ["id"]})
    assert settled.noise == "untraced" and settled.digest
    constant = dataclasses.replace(record, sql="SELECT 1")
    settled = gold.settle(constant, source, {"orders": ["id"]})
    assert settled.noise == "untraced" and settled.detail == "reads no table"


def test_mark() -> None:
    """A digest ignores row order but not row counts."""
    assert gold.mark([(1, "a"), (2, "b")]) == gold.mark([(2, "b"), (1, "a")])
    assert gold.mark([(1, "a")]) != gold.mark([(1, "a"), (1, "a")])

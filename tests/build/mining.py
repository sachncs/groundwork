# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: definitions mined from past questions and their SQL."""

import dataclasses
import json
import pathlib
import tempfile
from collections.abc import Mapping, Sequence

import pytest

from groundwork.build import discovery
from groundwork.build import mining
from groundwork.build import units
from groundwork.core import errors

SCHEMA: Mapping[str, Sequence[str]] = {
    "customers": ("id", "name", "segment", "status", "city", "region"),
    "orders": ("id", "customer", "amount", "tax", "status"),
}
KEYS = ("customers.id", "orders.id")
Entry = mining.Entry


def found(*entries: mining.Entry) -> dict[str, discovery.Finding]:
    """Mines entries over SCHEMA.

    Args:
        *entries: The past questions.

    Returns:
        Each finding, by its unit's defining text.
    """
    mined = mining.mine(entries, SCHEMA, "sqlite", KEYS)
    return {finding.unit.text: finding for finding in mined}


def test_grams() -> None:
    """Phrases neither start nor end with common words or numbers."""
    assert mining.grams("How many of the 3 active customers?") == {
        "active",
        "customers",
        "active customers",
    }
    assert "rate of interest" in mining.grams("the rate of interest")


def test_groups() -> None:
    """The same unit in two queries is one finding used twice."""
    mined = found(
        Entry(
            "How many active customers are there?",
            "SELECT COUNT(*) FROM customers WHERE status = 1",
            "active customers refers to status = 1",
        ),
        Entry(
            "Names of active customers",
            "SELECT name FROM customers c WHERE c.status = 1",
        ),
    )
    active = mined["customers.status = 1"]
    assert active.uses == 2
    assert active.support == 2
    assert active.phrases[0] == "active customers"
    assert active.terms == ("active customers",)
    assert active.questions == (
        "How many active customers are there?",
        "Names of active customers",
    )
    assert active.origin == "history"


def test_support() -> None:
    """A query asked twice supports a unit once."""
    asked = Entry(
        "How many active customers are there?",
        "SELECT COUNT(*) FROM customers WHERE status = 1",
    )
    again = Entry(
        asked.question, "select count(*)  from customers" " where status = 1"
    )
    mined = found(asked, again)
    active = mined["customers.status = 1"]
    assert (active.uses, active.support) == (2, 1)


def test_admit() -> None:
    """One query alone admits a unit only when the dictionary agrees."""
    mined = found(
        Entry(
            "How many dormant customers are there?",
            "SELECT COUNT(*) FROM customers WHERE status = 0",
            "dormant customers refers to status = 0",
        ),
        Entry(
            "Which customers live in Paris?",
            "SELECT name FROM customers WHERE city = 'Paris'",
        ),
        Entry(
            "Customers in segment 3",
            "SELECT name FROM customers WHERE segment = 3",
        ),
        Entry(
            "How many customers are in segment 3?",
            "SELECT COUNT(*) FROM customers WHERE segment = 3",
        ),
        Entry(
            "How many lapsed customers are there?",
            "SELECT COUNT(*) FROM customers WHERE status = 0 OR region = 9",
            "lapsed customers refers to status = 0 OR region = 9",
        ),
        Entry(
            "Customers of Paris or region 4",
            "SELECT name FROM customers WHERE city = 'Paris' OR region = 4",
        ),
        Entry(
            "Key accounts",
            "SELECT name FROM customers WHERE segment = 3 OR region = 1",
        ),
        Entry(
            "How many key accounts?",
            "SELECT COUNT(*) FROM customers WHERE 1 = region OR segment = 3",
        ),
    )
    described = {
        "customers.status": "0 = lapsed, 1 = active",
        "customers.city": "The city of the customer",
    }
    admitted, held = mining.admit(mined.values(), described)
    assert [finding.unit.text for finding in admitted] == [
        "customers.region = 9 OR customers.status = 0",
        "customers.region = 1 OR customers.segment = 3",
    ]
    assert [finding.unit.text for finding in held] == [
        "customers.status = 0",
        "customers.city = 'Paris'",
        "customers.segment = 3",
        "customers.city = 'Paris' OR customers.region = 4",
    ]
    dormant = mined["customers.status = 0"]
    assert mining.confirmed(dormant, {"customers.status": "0 = dormant"})
    assert mining.coded(dormant.unit)
    assert not mining.confirmed(mined["customers.status = 0"], {})
    city = mined["customers.city = 'Paris'"]
    told = {"customers.city": "The cities customers live in; Paris"}
    assert "paris" in city.phrases[0] and not city.terms
    assert not mining.confirmed(city, told)
    named = dataclasses.replace(city, terms=("cities",))
    assert not mining.confirmed(named, told)
    assert mining.confirmed(dataclasses.replace(city, terms=("live",)), told)


def test_stem() -> None:
    """Plurals match their singular; short words and -ss are kept."""
    assert mining.stem("customers") == "customer"
    assert mining.stem("bus") == "bus"
    assert mining.stem("class") == "class"
    assert mining.stem("cities") == "city"
    assert mining.stem("city") == "city"


def test_focus() -> None:
    """Each unit of one query is named by its own words."""
    mined = found(
        Entry(
            "How many active customers live in Paris?",
            "SELECT COUNT(*) FROM customers"
            " WHERE status = 1 AND city = 'Paris'",
            "active refers to status = 1",
        ),
        Entry(
            "Total spend by segment for completed orders",
            "SELECT c.segment, SUM(o.amount) FROM orders o JOIN customers c"
            " ON o.customer = c.id WHERE o.status = 'done'"
            " GROUP BY c.segment",
            "completed refers to status = 'done'",
        ),
    )
    assert mined["customers.status = 1"].phrases[0] == "active"
    assert "paris" in mined["customers.city = 'Paris'"].phrases[0]
    assert mined["orders.status = 'done'"].phrases[0] == "completed"
    spend = mined["SUM(orders.amount) by customers.segment"]
    assert spend.phrases[0] == "spend by segment"
    assert mined["customers.id = orders.customer"].phrases[0] == (
        "customers and orders"
    )


def test_shared() -> None:
    """A term evidence gives two units is kept by both."""
    mined = found(
        Entry(
            "Count the active customers",
            "SELECT COUNT(*) FROM customers WHERE status = 1",
            "active customers refers to status = 1",
        ),
        Entry(
            "Which active customers are in region 3?",
            "SELECT name FROM customers WHERE region = 3",
            "active customers refers to region = 3",
        ),
    )
    assert mined["customers.status = 1"].phrases[0] == "active customers"
    assert mined["customers.region = 3"].phrases[0] == "active customers"


def test_renamed() -> None:
    """An accidental shared title moves to a free phrase."""
    mined = found(
        Entry(
            "Big trade orders",
            "SELECT o.id FROM orders o JOIN customers c ON o.customer = c.id"
            " WHERE o.amount > 100 AND c.segment = 'trade'",
        ),
    )
    titles = [finding.phrases[0] for finding in mined.values()]
    assert len(set(titles)) == len(titles)
    assert "big trade orders" in titles


def test_labelled() -> None:
    """With no free phrase left, a title falls back to the label."""
    mined = found(
        Entry("Orders", "SELECT id FROM orders WHERE amount > 1 AND tax > 1")
    )
    assert sorted(finding.phrases[0] for finding in mined.values()) == [
        "orders",
        "tax subset",
    ]


def test_kinds() -> None:
    """A clause about a filter does not define a ratio."""
    mined = found(
        Entry(
            "Share of completed orders",
            "SELECT SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END)"
            " * 100 / COUNT(*) FROM orders",
            "completed refers to status = 'done'; share = completed"
            " orders / all orders",
        ),
    )
    (ratio,) = mined.values()
    assert ratio.unit.kind == "ratio"
    assert ratio.terms == ("share",)


def test_term() -> None:
    """A term keeps its own words, and at most three of them."""
    assert mining.term("The active customers") == "active customers"
    assert mining.term("the") == ""
    assert mining.term("rate of the") == "rate"
    assert mining.term("one two three four") == ""


def test_weigh() -> None:
    """Evidence about the unit weighs most, even without a verb."""
    weights = mining.weigh(
        Entry(
            "Which ones?",
            "SELECT 1",
            "customers with status 1 count as dormant; the = status = 1",
        ),
        units.extract(
            "SELECT id FROM customers WHERE status = 1", SCHEMA, "sqlite"
        )[0],
    )
    assert weights["dormant"] == mining.ANCHORED - mining.ASKED
    assert weights["ones"] == mining.ASKED
    assert not mining.terms(
        Entry("", "", "the = status = 1"),
        units.extract(
            "SELECT id FROM customers WHERE status = 1", SCHEMA, "sqlite"
        )[0],
    )


def test_hidden() -> None:
    """Units that read hidden columns are never found."""
    mined = mining.mine(
        [
            Entry(
                "Customers in Paris",
                "SELECT id FROM customers WHERE city = 'Paris'"
                " AND status = 1",
            )
        ],
        SCHEMA,
        "sqlite",
        hidden=("customers.city",),
    )
    assert [finding.unit.text for finding in mined] == ["customers.status = 1"]


def test_untraced() -> None:
    """SQL that does not trace against the catalog is skipped."""
    assert not found(
        Entry("Broken", "SELECT nothing FROM nowhere"),
        Entry("Two", "SELECT 1; SELECT 2"),
    )


def write(folder: str, lines: Sequence[object]) -> pathlib.Path:
    """Writes a history file.

    Args:
        folder: Where the file goes.
        lines: Each line, as an object or raw text.

    Returns:
        The file.
    """
    file = pathlib.Path(folder) / "history.jsonl"
    file.write_text(
        "\n".join(
            line if isinstance(line, str) else json.dumps(line)
            for line in lines
        )
        + "\n",
        encoding="utf-8",
    )
    return file


def test_read() -> None:
    """Held-out lines and other databases are never read."""
    lines = [
        {
            "id": 1,
            "database": "shop",
            "question": "Active customers?",
            "sql": "SELECT 1",
            "evidence": "active refers to status = 1",
            "split": "history",
        },
        {"database": "shop", "sql": "SELECT 2", "split": "test"},
        {"database": "bank", "sql": "SELECT 3", "split": "history"},
        "",
        {"sql": "SELECT 4", "evidence": None},
    ]
    with tempfile.TemporaryDirectory() as folder:
        file = write(folder, lines)
        assert mining.read(file, "shop") == (
            Entry(
                "Active customers?", "SELECT 1", "active refers to status = 1"
            ),
            Entry("", "SELECT 4"),
        )
        assert [entry.sql for entry in mining.read(file)] == [
            "SELECT 1",
            "SELECT 3",
            "SELECT 4",
        ]


@pytest.mark.parametrize(
    "line", ["not json", json.dumps(["SELECT 1"]), json.dumps({"sql": ""})]
)
def test_malformed(line: str) -> None:
    """A line that is not an object with SQL is refused.

    Args:
        line: The bad line.
    """
    with tempfile.TemporaryDirectory() as folder:
        file = write(folder, [{"sql": "SELECT 1"}, line])
        with pytest.raises(errors.Invalid, match=":2:"):
            mining.read(file)


def test_missing() -> None:
    """A file that cannot be read is refused."""
    with tempfile.TemporaryDirectory() as folder:
        with pytest.raises(errors.Invalid):
            mining.read(pathlib.Path(folder) / "absent.jsonl")

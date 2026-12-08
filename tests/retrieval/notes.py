# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the forms a concept takes, and the columns each covers."""

import re

from groundwork.bundle import definition
from groundwork.core import values
from groundwork.retrieval import notes

ORDERS = values.Asset(
    source="shop",
    name="orders",
    kind="table",
    columns=(
        values.Column("id", "INTEGER", key=True),
        values.Column("status", "TEXT", "Where the order stands."),
        values.Column("amount", "REAL", " ".join(["word"] * 20)),
    ),
)
TABLE = values.Concept(
    path="shop/orders",
    kind="SQLite Table",
    title="orders",
    body="# orders\n\n" + " ".join(["text"] * 80),
    binding=values.Binding("shop", "table", "orders"),
)
TERM = values.Concept(
    path="terms/done",
    kind="Attested Computation",
    title="Done orders",
    description="The orders rows where status = 'done'.",
    body="# Done orders\n\n" + " ".join(["said"] * 40) + "\n\n# Questions",
    extensions={
        definition.COMPUTATION: (
            "SELECT * FROM orders WHERE orders.status = 'done'"
        ),
        definition.KEY: {
            "source": "shop",
            "tables": ["orders", "customers"],
            "columns": ["orders.amount", "orders.id", "orders.status"],
        },
    },
)


def test_table() -> None:
    """A table shows a focused brief, a whole brief, then its body."""
    forms = notes.Scribe([ORDERS]).forms(TABLE, {"orders.status", "x.y"})
    assert [len(forms), forms[-1].text] == [3, TABLE.body]
    focused, whole, full = forms
    assert focused.text == ("## orders\n- `status`: Where the order stands.")
    assert focused.covers == {"orders.status", "orders.*"}
    assert "- `id` (key)" in whole.text
    assert "word ..." in whole.text
    assert (
        whole.covers
        == full.covers
        == {
            "orders.id",
            "orders.status",
            "orders.amount",
            "orders.*",
        }
    )
    assert len(notes.Scribe([ORDERS]).forms(TABLE)) == 2


def test_definition() -> None:
    """A definition covers what its SQL names, with a line per table."""
    brief, full = notes.Scribe([ORDERS]).forms(TERM)
    assert (
        brief.covers
        == full.covers
        == {
            "orders.status",
            "orders.*",
            "customers.*",
        }
    )
    assert "```sql" in brief.text
    assert "# Questions" in full.text
    assert brief.text.endswith(
        "Reads:\n- customers\n" "- orders: `status` (Where the order stands.)"
    )
    assert brief.size < full.size


def test_other() -> None:
    """Any other concept is its body, covering nothing."""
    page = values.Concept(path="index", kind="Reference", body=" Hello ")
    assert notes.Scribe([]).forms(page) == (notes.Note("index", "Hello"),)
    assert not notes.Scribe([]).forms(values.Concept("x", "Reference"))
    assert notes.named('SELECT t."A b" FROM t', "a B")
    assert not notes.named("SELECT ids FROM t", "id")
    assert notes.shorten("a b c", 2) == "a b ..."


def test_named() -> None:
    """A name is found whole, in any case, as a pattern finds it."""
    texts = (
        "SELECT a_b, Ab, x.ab FROM ab_c",
        "ab",
        "(ab)",
        "abab ab1 _ab ab_",
        "Ünïcode ab ünïcode",
        "",
        'SELECT "A B" FROM t WHERE ab=1',
    )
    names = ("ab", "AB", "a b", "a_b", "ünïcode", "b", "x.ab", "", "_")
    for text in texts:
        for name in names:
            pattern = r"(?<![\w])" + re.escape(name) + r"(?![\w])"
            expected = re.search(pattern, text, re.IGNORECASE) is not None
            assert notes.named(text, name) == expected, (text, name)

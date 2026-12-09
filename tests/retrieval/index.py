# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: tokenizing, field extraction and BM25 ranking."""

from groundwork.core import values
from groundwork.retrieval import index

BODY = """# Orders table

## Columns

| Column | Type | Description |
|:-------|------|-------------|
| `order_id` | STRING | The order. |
| amount | NUMERIC | Its value. |

Not a column | after the table.

col | kind
--- | ---
region | STRING
"""


def test_tokenize() -> None:
    """Words are lowercase runs of letters and digits."""
    assert index.tokenize("Order_ID, FY2026 & net-profit!") == [
        "order",
        "id",
        "fy2026",
        "net",
        "profit",
    ]


def test_headings() -> None:
    """Every ATX heading's text is found without its hashes."""
    assert index.headings(BODY + "#Not a heading\n### Closed ###\n") == [
        "Orders table",
        "Columns",
        "Closed",
    ]


def test_columns() -> None:
    """The first cell of each table body row names a column."""
    assert index.columns(BODY) == ["order_id", "amount", "region"]


def test_words() -> None:
    """Title, description, tags, headings and columns are indexed."""
    concept = values.Concept(
        path="sales/orders",
        kind="Table",
        title="Orders",
        description="One row per order.",
        tags=("purchases",),
        body=BODY,
    )
    words = index.words(concept)
    for word in ("orders", "row", "purchases", "columns", "amount", "id"):
        assert word in words
    assert "value" not in words


def test_rank() -> None:
    """Matches in more fields, and rarer words, score higher."""
    concepts = [
        values.Concept(path="a", kind="T", title="Orders", tags=("orders",)),
        values.Concept(path="b", kind="T", title="Orders archive"),
        values.Concept(path="c", kind="T", title="Refunds"),
        values.Concept(path="d", kind="T", title="Orders", body=BODY),
    ]
    scores = index.Index(concepts).score("orders")
    assert [path for path, _ in scores] == ["a", "b", "d"]
    assert all(score > 0 for _, score in scores)
    assert index.Index(concepts).score("refunds")[0][0] == "c"
    assert not index.Index(concepts).score("unknown words")
    assert not index.Index(concepts).score("")


def test_ties() -> None:
    """Equal scores are ordered by path."""
    concepts = [
        values.Concept(path="z", kind="T", title="Profit"),
        values.Concept(path="y", kind="T", title="Profit"),
    ]
    assert [path for path, _ in index.Index(concepts).score("profit")] == [
        "y",
        "z",
    ]


def test_mirror() -> None:
    """Concepts whose words weigh alike score exactly alike.

    Each side's words are held by one to five of its concepts, so
    they weigh apart, and the sides mirror each other: their full
    titles tie whatever order a set yields their words in.
    """
    sides = {
        "b": ("apple", "blossom", "cider", "pruning", "ladder"),
        "a": ("grape", "trellis", "wine", "cellar", "barrel"),
    }
    concepts = [
        values.Concept(
            path=f"{name}/{place}", kind="T", title=" ".join(words[place:])
        )
        for name, words in sides.items()
        for place in range(len(words))
    ]
    query = " ".join(word for words in sides.values() for word in words)
    scores = index.Index(concepts).score(query)
    assert scores[0][1] == scores[1][1]
    assert [path for path, _ in scores[:2]] == ["a/0", "b/0"]


def test_empty() -> None:
    """An empty index, or concepts without words, score nothing."""
    assert not index.Index([]).score("orders")
    blank = [values.Concept(path="a", kind="T")]
    assert not index.Index(blank).score("orders")


def test_among() -> None:
    """Scores among some concepts count statistics over them alone."""
    concepts = [
        values.Concept(path="a", kind="T", title="Orders shipped"),
        values.Concept(path="b", kind="T", title="Orders archive"),
        values.Concept(path="c", kind="T", title="Orders orders orders"),
        values.Concept(path="d", kind="T", title="Refunds"),
    ]
    whole = index.Index(concepts)
    kept = index.Index([concepts[0], concepts[3]])

    def among(path: str) -> bool:
        """Admits the first and last concepts.

        Args:
            path: A concept path.

        Returns:
            True for "a" and "d".
        """
        return path in ("a", "d")

    assert whole.score("orders shipped", among) == kept.score("orders shipped")
    assert whole.score("orders shipped", among) != [
        pair for pair in whole.score("orders shipped") if among(pair[0])
    ]
    assert not whole.score("orders", lambda path: False)

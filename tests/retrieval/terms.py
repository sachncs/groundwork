# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the words, literals and numbers a question carries."""

from groundwork.retrieval import terms


def test_words() -> None:
    """Filler goes, plurals drop, names split, each word once."""
    assert terms.words("The shops' AvgOrderValue and order_id") == (
        "shop",
        "avg",
        "order",
        "value",
        "id",
    )
    assert terms.words("cities, dogs and the cities") == (
        "city",
        "dog",
    )
    assert terms.stem("bus") == "bus"


def test_literals() -> None:
    """Quotes, capitalized runs and mixed tokens are literals."""
    found = terms.extract(
        "Which shop of Little Harbour Bank of Trade opened on"
        " 2010-01-01, named 'corner deli', with more than 500 staff?"
    )
    assert found.literals == (
        "corner deli",
        "Little Harbour Bank of Trade",
        "2010-01-01",
    )
    assert found.numbers == ("500",)
    assert "harbour" in found.words


def test_capitals() -> None:
    """The first word, and a lone filler word, are not literals."""
    assert not terms.extract("Show The table").literals
    assert terms.capitals(["List", "Ana", "of", "x"]) == ["Ana"]
    assert terms.capitals(["a", "North", "of", "South", "Pole"]) == [
        "North of South Pole"
    ]
    assert not terms.extract("").words

# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: the words, literals and numbers a question carries."""

from groundwork.retrieval import terms


def test_words() -> None:
    """Filler goes, plurals drop, names split, each word once."""
    assert terms.words("The schools' AvgScrRead and order_id") == (
        "school",
        "avg",
        "scr",
        "read",
        "order",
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
        "Which school of Fresno County Office of Education opened on"
        " 2010-01-01, named 'lincoln high', with more than 500 pupils?"
    )
    assert found.literals == (
        "lincoln high",
        "Fresno County Office of Education",
        "2010-01-01",
    )
    assert found.numbers == ("500",)
    assert "fresno" in found.words


def test_capitals() -> None:
    """The first word, and a lone filler word, are not literals."""
    assert not terms.extract("Show The table").literals
    assert terms.capitals(["List", "Ana", "of", "x"]) == ["Ana"]
    assert terms.capitals(["a", "North", "of", "South", "Pole"]) == [
        "North of South Pole"
    ]
    assert not terms.extract("").words

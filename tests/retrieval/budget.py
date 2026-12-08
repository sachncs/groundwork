# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: filling a token budget by the weight each note adds."""

from groundwork.retrieval import budget
from groundwork.retrieval import notes


def note(path: str, words: int, *covers: str) -> notes.Note:
    """Builds a note of a given size.

    Args:
        path: The concept ID.
        words: How many whitespace tokens its text takes.
        *covers: What it covers.

    Returns:
        The note.
    """
    return notes.Note(path, " ".join(["w"] * words), frozenset(covers))


def test_skip() -> None:
    """A note too large is skipped and the fill goes on."""
    large = note("large", 50, "t.a")
    small = note("small", 5, "t.b")
    taken = budget.fill([large, small], {"t.a": 9.0, "t.b": 1.0}, 20)
    assert taken == [small]


def test_ratio() -> None:
    """Weight added per token decides; covered weight counts once."""
    first = note("first", 10, "t.a", "t.b")
    second = note("second", 2, "t.a")
    third = note("third", 4, "t.c")
    weights = {"t.a": 2.0, "t.b": 2.0, "t.c": 0.4}
    taken = budget.fill([first, second, third], weights, 100)
    assert [entry.path for entry in taken] == ["second", "first", "third"]
    assert not budget.fill([note("x", 3, "t.z")], weights, 100)


def test_forms() -> None:
    """A brief comes first; leftover tokens grow it to its full form."""
    brief = note("t", 3, "t.a", "t.*")
    whole = note("t", 6, "t.a", "t.b", "t.*")
    full = note("t", 12, "t.a", "t.b", "t.*")
    weights = {"t.a": 1.0}
    assert budget.fill([full, whole, brief], weights, 3) == [brief]
    assert budget.fill([full, whole, brief], weights, 8) == [whole]
    assert budget.fill([full, whole, brief], weights, 12) == [full]
    weights["t.b"] = 0.1
    other = note("u", 4, "u.a")
    weights["u.a"] = 1.0
    assert budget.fill([brief, whole, other], weights, 10) == [whole, other]
    assert budget.fill([brief, whole, other], weights, 9) == [brief, other]


def test_grow() -> None:
    """Leftover tokens go first to the move that shows new columns."""
    first = note("a", 2, "t.a")
    wider = note("a", 4, "t.a", "t.b")
    second = note("b", 2, "u.a")
    longer = note("b", 3, "u.a")
    forms = budget.group([first, wider, second, longer])
    grown = budget.grow({"a": first, "b": second}, forms, 2)
    assert grown == [wider, second]
    grown = budget.grow({"a": first, "b": second}, forms, 3)
    assert grown == [wider, longer]


def test_weigh() -> None:
    """A ranked list weighs what each concept covers by its rank."""
    weights = budget.weigh(
        [
            [note("a", 1, "t.x"), note("a", 3, "t.x", "t.y")],
            [],
            [note("c", 1, "t.y", "t.z")],
        ]
    )
    assert weights == {
        "a": 1.0,
        "t.x": 1.0,
        "t.y": 1.0,
        "c": 1 / 3,
        "t.z": 1 / 3,
    }


def test_seed() -> None:
    """A heavy note the best ratio would crowd out is kept by a seed."""
    light = note("light", 6, "t.a")
    other = note("other", 6, "t.b")
    heavy = note("heavy", 10, "t.c")
    weights = {"t.a": 3.1, "t.b": 3.1, "t.c": 5.0}
    assert budget.fill([light, other, heavy], weights, 11) == [heavy]
    assert budget.fill([light, other, heavy], weights, 12) == [light, other]


def test_seeds() -> None:
    """Seeds are the heaviest notes that fit and weigh anything."""
    forms = budget.group(
        [
            note("a", 2, "t.a"),
            note("a", 9, "t.a", "t.b"),
            note("b", 3, "t.c"),
            note("c", 2, "t.z"),
            note("d", 50, "t.d"),
        ]
    )
    weights = {"t.a": 1.0, "t.b": 1.0, "t.c": 0.5, "t.d": 9.0}
    assert [seed.path for seed in budget.seeds(forms, weights, 10)] == [
        "a",
        "b",
    ]
    assert budget.seeds(forms, weights, 10)[0].size == 9
    both = [note("a", 1, "t.a"), note("b", 1, "t.a", "t.c")]
    assert budget.total(both, weights) == 1.5

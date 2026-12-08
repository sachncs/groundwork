# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Budget: filling a token budget with the notes that cover the most.

A reader is shown at most a budget of whitespace tokens. fill spends
it greedily: at each turn it makes the move that adds the most
weight per token, where a move takes the smallest form of a new
concept or grows a taken note to its next larger form, and adds the
weight of each column or table it covers that nothing taken so far
covers, and of its concept when it is new. A move that does not fit
is skipped and the fill goes on, so one large note never ends it.
Since a ratio can pass over the one heavy note that weighs most, the
fill is tried again seeded with each of the heaviest notes, and the
fill that covers the most weight is kept.
Once no move adds weight, the tokens left over grow the notes taken,
one form at a time, the move that shows the most new columns per
token first, so a large budget shows the fuller forms and a small
one the briefs.

Every arm fills its budget this way. What differs is the weight: a
ranked list lends each concept, and what it covers, the reciprocal
of its rank (weigh); retrieval's own loop weighs columns by what the
question names.

Typical use:

    >>> from groundwork.retrieval import budget, notes
    >>> small = notes.Note("a", "one two", frozenset({"t.x"}))
    >>> large = notes.Note("b", "one two three four", frozenset({"t.y"}))
    >>> taken = budget.fill([large, small], {"t.x": 1.0, "t.y": 1.0}, 3)
    >>> [note.path for note in taken]
    ['a']
"""

import math
from collections.abc import Iterable, Mapping, Sequence

from groundwork.retrieval import notes

SEEDS = 3


def group(found: Sequence[notes.Note]) -> dict[str, list[notes.Note]]:
    """Gathers each concept's forms, the smallest first.

    Args:
        found: The notes; those that share a path are forms of one
            concept.

    Returns:
        Each concept's forms by its ID, in order of first mention.
    """
    forms: dict[str, list[notes.Note]] = {}
    for note in found:
        forms.setdefault(note.path, []).append(note)
    return {
        path: sorted(listed, key=lambda note: note.size)
        for path, listed in forms.items()
    }


def gain(
    note: notes.Note, covered: set[str], weights: Mapping[str, float]
) -> float:
    """Measures the weight a note adds to what is covered.

    Args:
        note: The note.
        covered: What the notes taken so far cover, with their
            concepts' IDs.
        weights: The weight of each column, table and concept.

    Returns:
        The summed weight of what it covers that nothing taken
        covers, and of its own concept, summed exactly so the order
        a set yields them in never moves it.
    """
    fresh = (note.covers | {note.path}) - covered
    return math.fsum(weights.get(name, 0.0) for name in fresh)


def fill(
    found: Sequence[notes.Note],
    weights: Mapping[str, float],
    budget: int,
) -> list[notes.Note]:
    """Takes the notes that cover the most weight per token.

    At each turn every move is weighed: taking the smallest form of
    a concept not yet taken, or moving a taken note to its next
    larger form. The move that adds the most weight per added token
    and fits is made; moves that do not fit are skipped.

    Taking the best ratio first can leave out the one heavy note that
    matters most, once light notes have used the budget up. So the
    fill is run again seeded with each of the SEEDS heaviest notes,
    and the fill whose notes cover the most weight in all is kept;
    the unseeded fill wins a tie.

    Args:
        found: The candidate notes, best ranked first; those that
            share a path are forms of one concept, of which at most
            one is taken.
        weights: The weight of each column, table and concept; what
            has no weight adds nothing.
        budget: The most whitespace tokens the notes may take.

    Returns:
        The notes taken, in the order they were first taken, each in
        the largest of its forms the leftover tokens allowed.
    """
    forms = group(found)
    chosen, spent = greedy(forms, weights, budget, {})
    most = total(chosen.values(), weights)
    for seed in seeds(forms, weights, budget):
        tried, used = greedy(forms, weights, budget, {seed.path: seed})
        weighed = total(tried.values(), weights)
        if weighed > most:
            chosen, spent, most = tried, used, weighed
    return grow(chosen, forms, budget - spent)


def greedy(
    forms: Mapping[str, Sequence[notes.Note]],
    weights: Mapping[str, float],
    budget: int,
    start: Mapping[str, notes.Note],
) -> tuple[dict[str, notes.Note], int]:
    """Makes the move that adds the most weight per token, until none.

    Args:
        forms: Each concept's forms, the smallest first.
        weights: The weight of each column, table and concept.
        budget: The most whitespace tokens the notes may take.
        start: The notes taken before the first move.

    Returns:
        The notes taken, by concept ID in the order first taken, and
        the tokens they take.
    """
    chosen = dict(start)
    spent = sum(note.size for note in chosen.values())
    while True:
        covered = set(chosen).union(*(note.covers for note in chosen.values()))
        best: notes.Note | None = None
        ratio = 0.0
        for path, listed in forms.items():
            held = chosen.get(path)
            larger = [
                form
                for form in listed
                if held is None or form.size > held.size
            ]
            if not larger:
                continue
            extra = larger[0].size - (held.size if held else 0)
            if spent + extra > budget:
                continue
            added = gain(larger[0], covered, weights) / max(extra, 1)
            if added > ratio:
                best, ratio = larger[0], added
        if best is None:
            return chosen, spent
        held = chosen.get(best.path)
        spent += best.size - (held.size if held else 0)
        chosen[best.path] = best


def seeds(
    forms: Mapping[str, Sequence[notes.Note]],
    weights: Mapping[str, float],
    budget: int,
) -> list[notes.Note]:
    """Picks the notes that weigh the most on their own.

    Args:
        forms: Each concept's forms, the smallest first.
        weights: The weight of each column, table and concept.
        budget: The most whitespace tokens the notes may take.

    Returns:
        Up to SEEDS notes, the heaviest first: for each concept, its
        smallest form among the heaviest that fit the budget. Ties
        go to the concept met first; a note that weighs nothing is
        never a seed.
    """
    heaviest = []
    for order, listed in enumerate(forms.values()):
        fitting = [form for form in listed if form.size <= budget]
        if not fitting:
            continue
        weighed = [gain(form, set(), weights) for form in fitting]
        top = max(weighed)
        if top > 0:
            form = fitting[weighed.index(top)]
            heaviest.append((-top, order, form))
    heaviest.sort(key=lambda entry: entry[:2])
    return [form for _, _, form in heaviest[:SEEDS]]


def total(taken: Iterable[notes.Note], weights: Mapping[str, float]) -> float:
    """Measures the weight some notes cover together.

    Args:
        taken: The notes.
        weights: The weight of each column, table and concept.

    Returns:
        The summed weight of every column, table and concept they
        cover, each once, summed exactly.
    """
    covered: set[str] = set()
    for note in taken:
        covered |= note.covers | {note.path}
    return math.fsum(weights.get(name, 0.0) for name in sorted(covered))


def grow(
    chosen: Mapping[str, notes.Note],
    forms: Mapping[str, Sequence[notes.Note]],
    left: int,
) -> list[notes.Note]:
    """Spends leftover tokens on fuller forms of the notes taken.

    Args:
        chosen: Each note taken, by its concept's ID, in order.
        forms: Each concept's forms, the smallest first.
        left: The tokens left over.

    Returns:
        The notes, in the order taken. At each turn the note whose
        next larger form fits and shows the most columns nothing
        shown covers, per added token, moves to that form; when no
        move shows a new column, the first that fits moves.
    """
    shown = dict(chosen)
    while True:
        covered = set().union(*(note.covers for note in shown.values()))
        best: notes.Note | None = None
        ratio = -1.0
        for path, note in shown.items():
            larger = [form for form in forms[path] if form.size > note.size]
            if not larger or larger[0].size - note.size > left:
                continue
            extra = larger[0].size - note.size
            added = len(larger[0].covers - covered) / extra
            if added > ratio:
                best, ratio = larger[0], added
        if best is None:
            return list(shown.values())
        left -= best.size - shown[best.path].size
        shown[best.path] = best


def weigh(ranked: Sequence[Sequence[notes.Note]]) -> dict[str, float]:
    """Weighs what ranked concepts cover by their ranks.

    Args:
        ranked: Each ranked concept's forms, the best concept first.

    Returns:
        The weight of each concept and of what its largest form
        covers: the reciprocal of the best rank that covers it,
        counting from one.
    """
    weights: dict[str, float] = {}
    for place, listed in enumerate(ranked):
        if not listed:
            continue
        largest = max(listed, key=lambda note: note.size)
        share = 1.0 / (place + 1)
        for name in largest.covers | {largest.path}:
            weights[name] = max(weights.get(name, 0.0), share)
    return weights

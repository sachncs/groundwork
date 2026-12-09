# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Index: an in-memory BM25 index over the words of each concept.

Each concept is indexed by its title, description, tags, the
headings of its body, and the column names listed in the first cell
of each row of its Markdown tables. Words are runs of lowercase
letters and digits, so "order_id" is indexed as "order" and "id".

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.retrieval import index
    >>> concepts = [
    ...     values.Concept(path="sales/orders", kind="Table",
    ...                    title="Orders", tags=("purchases",)),
    ...     values.Concept(path="sales/refunds", kind="Table",
    ...                    title="Refunds"),
    ... ]
    >>> [path for path, _ in index.Index(concepts).score("orders")]
    ['sales/orders']
"""

import collections
import math
import re
from collections.abc import Callable
from collections.abc import Iterable

from groundwork.core import values

WORD = re.compile(r"[a-z0-9]+")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
DIVIDER = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
SATURATION = 1.2
LENGTH = 0.75


def tokenize(text: str) -> list[str]:
    """Splits text into lowercase words of letters and digits.

    Args:
        text: Any text.

    Returns:
        The words, in order, with repeats.
    """
    return WORD.findall(text.lower())


def headings(body: str) -> list[str]:
    """Finds the text of every ATX heading in a Markdown body.

    Args:
        body: The Markdown body.

    Returns:
        Each heading's text without its hashes.
    """
    found = []
    for line in body.splitlines():
        match = HEADING.match(line)
        if match:
            found.append(match.group(1))
    return found


def columns(body: str) -> list[str]:
    """Finds the column names listed in the body's Markdown tables.

    A table is a header row, a divider row of dashes, and body rows.
    The first cell of each body row names a column.

    Args:
        body: The Markdown body.

    Returns:
        The first cell of each table body row, without backticks.
    """
    found = []
    inside = False
    for line in body.splitlines():
        if DIVIDER.match(line):
            inside = True
            continue
        if inside and "|" in line:
            cells = line.strip().strip("|").split("|")
            found.append(cells[0].strip().strip("`"))
        else:
            inside = False
    return found


def words(concept: values.Concept) -> list[str]:
    """Lists every indexed word of a concept.

    Args:
        concept: The concept.

    Returns:
        The words of its title, description, tags, headings and
        column names, with repeats.
    """
    parts = [concept.title, concept.description, *concept.tags]
    parts += headings(concept.body) + columns(concept.body)
    return tokenize(" ".join(parts))


class Index:
    """A BM25 index over a fixed set of concepts.

    Attributes:
        counts: Each concept path with the count of each of its words.
        lengths: Each concept path with its number of indexed words.
        frequency: Each word with the number of concepts that hold it.
        average: The mean number of indexed words per concept.
    """

    def __init__(self, concepts: Iterable[values.Concept]) -> None:
        """Indexes the concepts.

        Args:
            concepts: The concepts to index; later duplicates of a
                path replace earlier ones.
        """
        self.counts: dict[str, collections.Counter[str]] = {}
        for concept in concepts:
            self.counts[concept.path] = collections.Counter(words(concept))
        self.lengths = {
            path: sum(count.values()) for path, count in self.counts.items()
        }
        self.frequency: collections.Counter[str] = collections.Counter()
        for count in self.counts.values():
            self.frequency.update(count.keys())
        total = sum(self.lengths.values())
        self.average = total / len(self.counts) if self.counts else 0.0

    def score(
        self, query: str, among: Callable[[str], bool] | None = None
    ) -> list[tuple[str, float]]:
        """Scores every concept that shares a word with the query.

        Args:
            query: Free text.
            among: Reports whether a concept path is scored, or None
                for every concept. When given, the index's statistics
                (how many concepts hold each word, how many there
                are and their mean length) are counted over the
                concepts it admits alone, so a concept it leaves out
                moves no score.

        Returns:
            Each matching concept path with its BM25 score, highest
            first, ties broken by path. Each score is the correctly
            rounded sum of its terms' shares, so it never depends on
            the order the shared terms are met in, and two concepts
            whose shares are equal tie exactly.
        """
        terms = set(tokenize(query))
        if among is None:
            paths = list(self.counts)
            size, average, frequency = len(paths), self.average, self.frequency
        else:
            paths = [path for path in self.counts if among(path)]
            size = len(paths)
            length = sum(self.lengths[path] for path in paths)
            average = length / size if size else 0.0
            frequency = collections.Counter(
                term
                for path in paths
                for term in terms & self.counts[path].keys()
            )
        scores = []
        for path in paths:
            count = self.counts[path]
            shared = terms & count.keys()
            if not shared:
                continue
            norm = 1 - LENGTH + LENGTH * self.lengths[path] / average
            total = math.fsum(
                rarity(size, frequency[term])
                * count[term]
                * (SATURATION + 1)
                / (count[term] + SATURATION * norm)
                for term in shared
            )
            scores.append((path, total))
        return sorted(scores, key=lambda pair: (-pair[1], pair[0]))


def rarity(size: int, holders: int) -> float:
    """Computes BM25's inverse document frequency.

    Args:
        size: How many concepts are counted.
        holders: How many of them hold the word.

    Returns:
        The weight, always positive.
    """
    return math.log(1 + (size - holders + 0.5) / (holders + 0.5))

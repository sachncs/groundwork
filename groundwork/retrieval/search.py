# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Search: finding the right concepts for a caller, without vectors.

An exact concept path or binding name answers at once. Otherwise
BM25 scores the concepts, each top hit lends a discounted score to
the concepts it links to, and the best hits are reranked in OKF's
conflict order: stable before draft before deprecated, then
human-reviewed before machine-confirmed before unverified, then fresh
before stale. Trust only orders hits; it never drops them.

Access is separate from trust. The caller's visible function decides
which concepts exist for the caller, and a hidden concept is left out
of every result and every link walk, so its existence never leaks.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.retrieval import search
    >>> concepts = [
    ...     values.Concept(path="glossary/pat", kind="Reference",
    ...                    title="Profit after tax",
    ...                    body="Computed by [PAT](/metrics/pat.md).",
    ...                    links=("metrics/pat",)),
    ...     values.Concept(path="metrics/pat", kind="Metric",
    ...                    title="PAT metric"),
    ... ]
    >>> engine = search.Search(concepts)
    >>> [hit.path for hit in engine.find("profit")]
    ['glossary/pat', 'metrics/pat']
    >>> [hit.path for hit in engine.find("glossary/pat")]
    ['glossary/pat']
    >>> [(link.path, link.text) for link in engine.related("glossary/pat")]
    [('metrics/pat', 'PAT')]
"""

import dataclasses
import datetime
from collections.abc import Callable, Collection, Iterable

from groundwork.bundle import links
from groundwork.bundle import trust
from groundwork.core import errors
from groundwork.core import values
from groundwork.retrieval import index

DISCOUNT = 0.5
EXACT = 1.0
DEPTH = 2
STATUSES = (
    values.Status.STABLE,
    values.Status.DRAFT,
    values.Status.DEPRECATED,
)
TIERS = (values.Tier.HUMAN, values.Tier.MACHINE, values.Tier.UNVERIFIED)
SUFFIX = ".md"


def everyone(concept: values.Concept) -> bool:
    """Lets every caller see every concept; the default visibility.

    Args:
        concept: The concept in question.

    Returns:
        Always True.
    """
    del concept  # Unused: every concept is visible.
    return True


def present() -> datetime.datetime:
    """Reads the current moment; the default clock.

    Returns:
        Now, in UTC.
    """
    return datetime.datetime.now(datetime.timezone.utc)


@dataclasses.dataclass(frozen=True, slots=True)
class Hit:
    """One concept found by a search.

    Attributes:
        path: The concept ID.
        score: The relevance: BM25, discounted for linked concepts,
            or 1.0 for an exact match.
        tier: The concept's trust tier.
        status: The concept's lifecycle status.
        stale: True when the concept's lease has run out.
    """

    path: str
    score: float
    tier: values.Tier
    status: values.Status
    stale: bool


@dataclasses.dataclass(frozen=True, slots=True)
class Relation:
    """A concept reached by following links from another.

    Attributes:
        path: The linked concept's ID.
        text: The text of the link that reached it.
        depth: How many links were followed: 1 or 2.
    """

    path: str
    text: str
    depth: int


def rank(hit: Hit) -> tuple[int, int, bool, float, str]:
    """Orders hits by status, tier, freshness, then relevance.

    Args:
        hit: A hit.

    Returns:
        A sort key: lower sorts first.
    """
    return (
        STATUSES.index(hit.status),
        TIERS.index(hit.tier),
        hit.stale,
        -hit.score,
        hit.path,
    )


class Search:
    """Finds concepts for a caller among a fixed set of concepts.

    Attributes:
        concepts: Each concept, keyed by concept ID.
        index: The BM25 index over every concept.
        clock: Reads the current moment, for judging freshness.
    """

    def __init__(
        self,
        concepts: Iterable[values.Concept],
        clock: Callable[[], datetime.datetime] = present,
    ) -> None:
        """Indexes the concepts.

        Args:
            concepts: Every concept in the bundle.
            clock: Reads the current moment.
        """
        self.concepts = {concept.path: concept for concept in concepts}
        self.index = index.Index(self.concepts.values())
        self.clock = clock

    def find(
        self,
        query: str,
        *,
        kinds: Collection[str] | None = None,
        source: str | None = None,
        limit: int = 10,
        visible: Callable[[values.Concept], bool] = everyone,
    ) -> list[Hit]:
        """Finds the concepts that best answer a query.

        Args:
            query: Free text, a concept ID, or a binding's asset name.
            kinds: The OKF types to keep, or None for all.
            source: The source a bound concept must come from, or None
                for any concept.
            limit: The most hits to return.
            visible: Reports whether the caller may see a concept.

        Returns:
            At most limit hits: exact matches alone when any exist,
            otherwise the best scored hits, reranked.
        """
        now = self.clock()
        exact = [
            self.hit(concept.path, EXACT, now)
            for concept in self.exact(query)
            if visible(concept) and self.admits(concept, kinds, source)
        ]
        if exact:
            return sorted(exact, key=rank)[: max(limit, 0)]
        scores = self.expand(query, limit, visible)
        candidates = sorted(
            (
                (path, score)
                for path, score in scores.items()
                if self.admits(self.concepts[path], kinds, source)
            ),
            key=lambda pair: (-pair[1], pair[0]),
        )[: max(limit, 0)]
        hits = [self.hit(path, score, now) for path, score in candidates]
        return sorted(hits, key=rank)

    def exact(self, query: str) -> list[values.Concept]:
        """Finds the concepts a query names exactly.

        Args:
            query: A concept ID, optionally with a leading "/" or a
                trailing ".md", or a binding's asset name in any case.

        Returns:
            The concepts with that ID or that bound asset name.
        """
        text = query.strip()
        path = text.lstrip("/")
        if path.endswith(SUFFIX):
            path = path[: -len(SUFFIX)]
        name = text.casefold()
        return [
            concept
            for concept in self.concepts.values()
            if concept.path == path
            or (
                concept.binding is not None
                and concept.binding.name.casefold() == name
            )
        ]

    def expand(
        self,
        query: str,
        limit: int,
        visible: Callable[[values.Concept], bool],
    ) -> dict[str, float]:
        """Scores visible concepts, then their one-hop neighbours.

        Args:
            query: Free text.
            limit: How many top hits lend their score to neighbours.
            visible: Reports whether the caller may see a concept.

        Returns:
            Each visible concept path with its score, counted over
            the visible concepts alone, so a hidden concept moves no
            visible one's score. A linked concept gets the linking
            hit's score times DISCOUNT, unless it scored higher on its
            own.
        """

        def among(path: str) -> bool:
            """Reports whether the caller may see a concept.

            Args:
                path: The concept's ID.

            Returns:
                True when it is visible.
            """
            return visible(self.concepts[path])

        ranked = self.index.score(
            query, None if visible is everyone else among
        )
        scores = dict(ranked)
        for path, score in ranked[: max(limit, 0)]:
            for target in self.concepts[path].links:
                neighbour = self.concepts.get(target)
                if neighbour is None or not visible(neighbour):
                    continue
                lent = score * DISCOUNT
                scores[target] = max(scores.get(target, 0.0), lent)
        return scores

    def admits(
        self,
        concept: values.Concept,
        kinds: Collection[str] | None,
        source: str | None,
    ) -> bool:
        """Reports whether a concept passes the caller's filters.

        Args:
            concept: The concept.
            kinds: The OKF types to keep, or None for all.
            source: The source a concept must be bound to, or None.

        Returns:
            True when the concept's type and source are wanted.
        """
        if kinds is not None and concept.kind not in kinds:
            return False
        if source is None:
            return True
        return concept.binding is not None and concept.binding.source == source

    def hit(self, path: str, score: float, now: datetime.datetime) -> Hit:
        """Describes one found concept with its trust and freshness.

        Args:
            path: The concept ID.
            score: Its relevance.
            now: The moment to judge freshness at.

        Returns:
            The hit.
        """
        concept = self.concepts[path]
        return Hit(
            path=path,
            score=score,
            tier=trust.tier(concept),
            status=concept.status,
            stale=trust.stale(concept, now),
        )

    def related(
        self,
        path: str,
        depth: int = DEPTH,
        visible: Callable[[values.Concept], bool] = everyone,
    ) -> list[Relation]:
        """Lists the visible concepts a concept links to.

        Hidden concepts are neither listed nor walked through.

        Args:
            path: The concept ID to start from.
            depth: How many links to follow: 1 or 2.
            visible: Reports whether the caller may see a concept.

        Returns:
            Each concept reached, once, nearest first and then in body
            order, with the text of the first link that reached it.
            Empty when the start is unknown or hidden.

        Raises:
            groundwork.core.errors.Invalid: The depth is not 1 or 2.
        """
        if not 1 <= depth <= DEPTH:
            raise errors.Invalid(f"depth must be 1 to {DEPTH}, not {depth}")
        start = self.concepts.get(path)
        if start is None or not visible(start):
            return []
        seen = {path}
        frontier = [start]
        found: list[Relation] = []
        for level in range(1, depth + 1):
            following = []
            for concept in frontier:
                for link in links.extract(concept.body):
                    target = links.resolve(concept.path, link.target)
                    neighbour = self.concepts.get(target or "")
                    if (
                        neighbour is None
                        or neighbour.path in seen
                        or not visible(neighbour)
                    ):
                        continue
                    seen.add(neighbour.path)
                    found.append(Relation(neighbour.path, link.text, level))
                    following.append(neighbour)
            frontier = following
        return found

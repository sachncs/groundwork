# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: exact lookups, expansion, reranking and hidden concepts."""

import datetime

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.retrieval import search

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 12, 1, tzinfo=UTC)
PAST = datetime.datetime(2026, 1, 1, tzinfo=UTC)
FUTURE = datetime.datetime(2027, 1, 1, tzinfo=UTC)


def clock() -> datetime.datetime:
    """Reads a fixed moment, so freshness is deterministic.

    Returns:
        The first of December 2026, UTC.
    """
    return NOW


def concept(path: str, title: str, *targets: str) -> values.Concept:
    """Builds a concept whose body links to the given concepts.

    Args:
        path: The concept ID.
        title: The title, which is what the index searches.
        *targets: Concept IDs the body links to, from the root.

    Returns:
        The concept.
    """
    body = " ".join(f"[{target}](/{target}.md)" for target in targets)
    return values.Concept(
        path=path, kind="Reference", title=title, body=body, links=targets
    )


def hidden(subject: values.Concept) -> bool:
    """Hides every concept under the secret folder.

    Args:
        subject: The concept in question.

    Returns:
        False for concepts under "secret/".
    """
    return not subject.path.startswith("secret/")


def test_exact() -> None:
    """An exact path or binding name short-circuits the search."""
    bound = values.Concept(
        path="sales/orders",
        kind="BigQuery Table",
        title="Orders",
        binding=values.Binding("warehouse", "table", "acme.sales.orders"),
    )
    other = concept("sales/archive", "Orders archive sales orders")
    engine = search.Search([bound, other], clock)
    for query in ("sales/orders", "/sales/orders.md", "ACME.Sales.Orders"):
        hits = engine.find(query)
        assert [hit.path for hit in hits] == ["sales/orders"], query
        assert hits[0].score == search.EXACT
    assert engine.find("sales/orders", limit=0) == []


def test_fallthrough() -> None:
    """A hidden or filtered exact match falls back to scoring."""
    engine = search.Search(
        [concept("secret/pat", "PAT"), concept("glossary/pat", "secret pat")],
        clock,
    )
    hits = engine.find("secret/pat", visible=hidden)
    assert [hit.path for hit in hits] == ["glossary/pat"]
    hits = engine.find("secret/pat", kinds={"Metric"})
    assert not hits


def test_expand() -> None:
    """Linked concepts join with a discounted score."""
    engine = search.Search(
        [
            concept("glossary/pat", "Profit after tax", "metrics/pat"),
            concept("metrics/pat", "Attested computation"),
            concept("other", "Unrelated"),
        ],
        clock,
    )
    hits = engine.find("profit")
    assert [hit.path for hit in hits] == ["glossary/pat", "metrics/pat"]
    assert hits[1].score == pytest.approx(hits[0].score * search.DISCOUNT)


def test_stronger() -> None:
    """A linked concept that scores higher alone keeps its score."""
    engine = search.Search(
        [
            concept("a", "profit", "b"),
            concept("b", "profit profit"),
            concept("c", "loss", "missing"),
        ],
        clock,
    )
    scores = {hit.path: hit.score for hit in engine.find("profit")}
    direct = dict(engine.index.score("profit"))
    assert scores == direct
    assert [hit.path for hit in engine.find("loss")] == ["c"]


def test_rerank() -> None:
    """Hits order by status, then tier, then freshness, then score."""
    machine = values.Event(by="groundwork/0.1", at=PAST)
    human = values.Event(by="human:ana", at=PAST)
    plain = concept("base", "pat")
    variants = [
        values.Concept(
            path="deprecated",
            kind="R",
            title="pat pat",
            status=values.Status.DEPRECATED,
            verified=(human,),
        ),
        values.Concept(
            path="draft", kind="R", title="pat", status=values.Status.DRAFT
        ),
        values.Concept(path="unverified", kind="R", title="pat"),
        values.Concept(
            path="machine", kind="R", title="pat", verified=(machine,)
        ),
        values.Concept(
            path="stale", kind="R", title="pat", verified=(human,), lease=PAST
        ),
        values.Concept(
            path="human",
            kind="R",
            title="pat",
            verified=(human,),
            lease=FUTURE,
        ),
    ]
    engine = search.Search([plain, *variants], clock)
    hits = engine.find("pat")
    assert [hit.path for hit in hits] == [
        "human",
        "stale",
        "machine",
        "base",
        "unverified",
        "draft",
        "deprecated",
    ]
    first = hits[0]
    assert (first.tier, first.status, first.stale) == (
        values.Tier.HUMAN,
        values.Status.STABLE,
        False,
    )
    assert hits[1].stale


def test_limit() -> None:
    """Only the best-scored hits are reranked and returned."""
    concepts = [concept(f"c{index}", "pat " * index) for index in range(1, 6)]
    engine = search.Search(concepts, clock)
    assert len(engine.find("pat", limit=2)) == 2
    assert not engine.find("pat", limit=0)


def test_hidden() -> None:
    """Hidden concepts never appear, even through links."""
    engine = search.Search(
        [
            concept("glossary/pat", "Profit", "secret/pat", "metrics/pat"),
            concept("secret/pat", "Profit secret"),
            concept("metrics/pat", "Metric"),
            concept("secret/deep", "Margin", "metrics/margin"),
            concept("metrics/margin", "Formula"),
        ],
        clock,
    )
    paths = [hit.path for hit in engine.find("profit", visible=hidden)]
    assert paths == ["glossary/pat", "metrics/pat"]
    assert not engine.find("margin", visible=hidden)
    assert [hit.path for hit in engine.find("margin")] == [
        "secret/deep",
        "metrics/margin",
    ]


def test_unmoved() -> None:
    """A hidden concept moves no visible concept's score."""
    shown = [
        concept("glossary/pat", "Profit and loss", "metrics/pat"),
        concept("metrics/pat", "Profit metric"),
    ]
    secret = [concept(f"secret/{n}", "Loss loss loss") for n in range(5)]
    alone = search.Search(shown, clock).find("profit loss")
    mixed = search.Search(shown + secret, clock)
    assert mixed.find("profit loss", visible=hidden) == alone
    assert mixed.find("profit loss") != alone


def test_filters() -> None:
    """Kinds and source narrow the hits."""
    table = values.Concept(
        path="sales/orders",
        kind="BigQuery Table",
        title="Orders",
        binding=values.Binding("warehouse", "table", "acme.sales.orders"),
    )
    term = concept("glossary/orders", "Orders")
    engine = search.Search([table, term])
    assert [
        hit.path for hit in engine.find("orders", kinds={"Reference"})
    ] == ["glossary/orders"]
    assert [hit.path for hit in engine.find("orders", source="warehouse")] == [
        "sales/orders"
    ]
    assert not engine.find("orders", source="logs")


def test_related() -> None:
    """Related walks up to two links, with each link's text."""
    engine = search.Search(
        [
            concept("a", "A", "b", "c", "missing"),
            concept("b", "B", "d", "a"),
            concept("c", "C", "b"),
            concept("d", "D", "e"),
            concept("e", "E"),
        ]
    )
    near = engine.related("a", depth=1)
    assert [(link.path, link.text, link.depth) for link in near] == [
        ("b", "b", 1),
        ("c", "c", 1),
    ]
    both = engine.related("a")
    assert [(link.path, link.depth) for link in both] == [
        ("b", 1),
        ("c", 1),
        ("d", 2),
    ]
    assert not engine.related("unknown")


def test_walls() -> None:
    """Hidden concepts are neither listed nor walked through."""
    engine = search.Search(
        [
            concept("a", "A", "secret/b"),
            concept("secret/b", "B", "c"),
            concept("c", "C"),
        ]
    )
    assert not engine.related("a", visible=hidden)
    assert not engine.related("secret/b", visible=hidden)
    assert [link.path for link in engine.related("a")] == ["secret/b", "c"]


def test_depth() -> None:
    """Depth must be one or two."""
    engine = search.Search([concept("a", "A")])
    for depth in (0, 3):
        with pytest.raises(errors.Invalid):
            engine.related("a", depth=depth)


def test_defaults() -> None:
    """The default clock is now in UTC and everyone sees everything."""
    moment = search.present()
    assert moment.tzinfo is not None
    assert search.everyone(concept("a", "A"))

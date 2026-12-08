# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: reading concepts from files and writing them back."""

import dataclasses
import datetime

from groundwork.bundle import okf
from groundwork.bundle import timestamps
from groundwork.core import values
from tests.bundle import sample

UTC = datetime.timezone.utc

ODD = """---
# Kept with the first key.
type: "BigQuery Table"
title:   Orders     # spacing kept
x-owner: {team: sales, since: 2026-01-01}
tags:
  - sales
superseded_by: null
verified: {by: human:ana, at: 2026-11-02}
status: retired
zeta: [3, 1, 2]
---
Body with [a link](other.md).
"""


def decode(text: str) -> values.Concept:
    """Decodes a concept that the test knows is one.

    Args:
        text: The file text.

    Returns:
        The concept.
    """
    concept = okf.decode("sales/orders", text)
    assert concept is not None
    return concept


def test_decode() -> None:
    """Every modeled key is read into its one-word field."""
    concept = decode(sample.ORDERS)
    assert concept.kind == "BigQuery Table"
    assert concept.title == "Orders"
    assert concept.description == "One row per order."
    assert concept.tags == ("sales", "purchases")
    assert concept.links == ("sales/refunds", "glossary/pat")
    assert concept.generated == values.Event(
        by="groundwork/0.1", at=datetime.datetime(2026, 11, 1, tzinfo=UTC)
    )
    assert concept.verified == (
        values.Event(
            by="human:ana", at=datetime.datetime(2026, 11, 2, tzinfo=UTC)
        ),
    )
    assert concept.lease == datetime.datetime(2027, 1, 1, tzinfo=UTC)
    assert concept.status is values.Status.STABLE
    assert concept.binding == values.Binding(
        source="warehouse", kind="table", name="acme.sales.orders"
    )
    assert concept.body.startswith("# Orders\n")
    assert not concept.extensions


def test_lenient() -> None:
    """Unknown status is not stable; a lone tag string is not split."""
    concept = decode(
        "---\ntype: Reference\ntags: 'a, b'\nstatus: retired\n"
        "title: 2026\ndescription: [x]\n---\n"
    )
    assert concept.tags == ("a, b",)
    assert concept.status is values.Status.DRAFT
    assert concept.title == "2026"
    assert concept.description == ""


def test_absent() -> None:
    """Null, empty text and empty lists count as absent."""
    concept = decode(
        "---\ntype: Reference\ntitle: ''\ntags: []\nstatus: ~\n"
        "verified: []\nstale_after: ''\ngenerated: ~\n"
        "x-groundwork-binding: ~\n---\n"
    )
    assert concept == values.Concept(
        path="sales/orders", kind="Reference", extensions={}
    )


def test_events() -> None:
    """Events are sorted oldest first; unusable ones are dropped."""
    concept = decode(
        "---\ntype: Reference\nverified:\n"
        "- {by: human:bo, at: 2026-12-02}\n"
        "- {by: human:ana, at: 2026-12-01}\n"
        "- {by: '', at: 2026-12-01}\n"
        "- {by: human:cy, at: someday}\n"
        "- just text\n"
        "generated: {by: groundwork/0.1}\n---\n"
    )
    assert [event.by for event in concept.verified] == [
        "human:ana",
        "human:bo",
    ]
    assert concept.generated is not None
    assert concept.generated.at == timestamps.FUTURE
    assert not decode("---\ntype: R\nverified: 3\n---\n").verified


def test_binding() -> None:
    """A binding needs a name; its fingerprint is read when present."""
    concept = decode(
        "---\ntype: BigQuery Table\nx-groundwork-binding:\n"
        "  source: warehouse\n  kind: table\n  name: a.b.c\n"
        "  fingerprint: {identity: i, structure: s, meaning: m}\n---\n"
    )
    assert concept.binding == values.Binding(
        source="warehouse",
        kind="table",
        name="a.b.c",
        fingerprint=values.Fingerprint("i", "s", "m"),
    )
    nameless = "---\ntype: T\nx-groundwork-binding: {source: w}\n---\n"
    assert decode(nameless).binding is None


def test_concepts() -> None:
    """Only frontmatter with a non-empty type makes a concept."""
    assert okf.decode("a", "# Just Markdown\n") is None
    assert okf.decode("a", "---\ntitle: No type\n---\n") is None
    assert okf.decode("a", "---\ntype: '  '\n---\n") is None
    assert okf.decode("a", "---\ntype: 3\n---\n") is None


def test_roundtrip() -> None:
    """An unchanged concept is written back byte for byte."""
    for text in (ODD, sample.ORDERS, sample.PAT):
        assert okf.encode(decode(text), text) == text


def test_preserve() -> None:
    """Changing one field rewrites only its key; the rest is kept."""
    concept = decode(ODD)
    changed = dataclasses.replace(concept, title="All orders")
    assert okf.encode(changed, ODD) == ODD.replace(
        "title:   Orders     # spacing kept\n", "title: All orders\n"
    )


def test_verify() -> None:
    """Adding a verification rewrites only the verified key."""
    concept = decode(ODD)
    event = values.Event(
        by="human:bo", at=datetime.datetime(2026, 12, 1, 9, tzinfo=UTC)
    )
    changed = dataclasses.replace(
        concept, verified=concept.verified + (event,)
    )
    text = okf.encode(changed, ODD)
    assert text == ODD.replace(
        "verified: {by: human:ana, at: 2026-11-02}\n",
        "verified:\n- by: human:ana\n  at: '2026-11-02'\n"
        "- by: human:bo\n  at: '2026-12-01T09:00:00Z'\n",
    )
    assert decode(text).verified == changed.verified


def test_remove() -> None:
    """Fields set to absent and dropped extensions lose their keys."""
    concept = decode(ODD)
    extensions = dict(concept.extensions)
    del extensions["zeta"]
    changed = dataclasses.replace(
        concept,
        title="",
        tags=(),
        status=values.Status.STABLE,
        extensions=extensions,
    )
    text = okf.encode(changed, ODD)
    assert "title:" not in text
    assert "tags:" not in text
    assert "status:" not in text
    assert "zeta:" not in text
    assert "superseded_by: null\n" in text
    assert "x-owner: {team: sales, since: 2026-01-01}\n" in text


def test_fresh() -> None:
    """A new concept is written in OKF order and reads back the same."""
    moment = datetime.datetime(2026, 11, 1, 12, tzinfo=UTC)
    concept = values.Concept(
        path="sales/orders",
        kind="BigQuery Table",
        title="Orders",
        description="One row per order.",
        body="See [PAT](/glossary/pat.md).\n",
        binding=values.Binding(
            "warehouse",
            "table",
            "acme.sales.orders",
            values.Fingerprint("i", "s", "m"),
        ),
        tags=("sales",),
        generated=values.Event(by="groundwork/0.1", at=moment),
        verified=(values.Event(by="human:ana", at=moment),),
        status=values.Status.DRAFT,
        lease=datetime.datetime(2027, 1, 1, tzinfo=UTC),
        extensions={"x-owner": "ana", "superseded_by": "sales/all"},
    )
    text = okf.encode(concept)
    assert text == (
        "---\ntype: BigQuery Table\ntitle: Orders\n"
        "description: One row per order.\ntags:\n- sales\n"
        "generated:\n  by: groundwork/0.1\n  at: '2026-11-01T12:00:00Z'\n"
        "verified:\n- by: human:ana\n  at: '2026-11-01T12:00:00Z'\n"
        "status: draft\nsuperseded_by: sales/all\n"
        "stale_after: '2027-01-01'\n"
        "x-groundwork-binding:\n  source: warehouse\n  kind: table\n"
        "  name: acme.sales.orders\n  fingerprint:\n    identity: i\n"
        "    structure: s\n    meaning: m\nx-owner: ana\n---\n"
        "See [PAT](/glossary/pat.md).\n"
    )
    assert decode(text) == dataclasses.replace(
        concept, links=("glossary/pat",)
    )


def test_unreadable() -> None:
    """Original text that cannot be read is replaced, not merged."""
    concept = values.Concept(path="a", kind="Reference", body="Hi\n")
    expected = "---\ntype: Reference\n---\nHi\n"
    assert okf.encode(concept, "---\n- broken\n---\n") == expected
    assert okf.encode(concept, "No frontmatter\n") == expected
    assert okf.encode(concept, "---\ntitle: x\n---\n") == expected


def test_modeled() -> None:
    """Extensions never override a modeled key."""
    concept = values.Concept(
        path="a", kind="Reference", extensions={"type": "Other"}
    )
    assert okf.encode(concept) == "---\ntype: Reference\n---\n"

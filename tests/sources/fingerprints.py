# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: fingerprints change with the part of an asset that changed."""

import dataclasses
import datetime

from groundwork.core import values
from groundwork.sources import fingerprints

ASSET = values.Asset(
    source="warehouse",
    name="acme.sales.orders",
    kind="table",
    columns=(
        values.Column(name="id", kind="INT64", key=True),
        values.Column(name="amount", kind="NUMERIC", description="Total"),
    ),
    references=(values.Reference("id", "acme.sales.lines", "order"),),
)


def test_stable() -> None:
    """Equal assets give equal fingerprints of SHA-256 width."""
    first = fingerprints.fingerprint(ASSET)
    assert first == fingerprints.fingerprint(dataclasses.replace(ASSET))
    assert len(first.structure) == len(first.meaning) == 64


def test_identity() -> None:
    """Recreating an asset changes only its identity."""
    created = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    first = fingerprints.fingerprint(ASSET)
    second = fingerprints.fingerprint(
        dataclasses.replace(ASSET, created=created)
    )
    assert first.identity != second.identity
    assert first.structure == second.structure
    assert first.meaning == second.meaning


def test_structure() -> None:
    """Adding a column changes the structure hash."""
    added = dataclasses.replace(
        ASSET, columns=ASSET.columns + (values.Column("note", "STRING"),)
    )
    first = fingerprints.fingerprint(ASSET)
    second = fingerprints.fingerprint(added)
    assert first.structure != second.structure
    assert first.identity == second.identity


def test_meaning() -> None:
    """A new description changes meaning but not structure."""
    described = dataclasses.replace(ASSET, description="Orders placed")
    first = fingerprints.fingerprint(ASSET)
    second = fingerprints.fingerprint(described)
    assert first.meaning != second.meaning
    assert first.structure == second.structure


def test_bare() -> None:
    """A new column without a description changes structure only."""
    before = values.Asset(
        source="warehouse",
        name="acme.sales.orders",
        kind="table",
        columns=(values.Column(name="id", kind="STRING", description="Key"),),
    )
    after = values.Asset(
        source="warehouse",
        name="acme.sales.orders",
        kind="table",
        columns=(
            values.Column(name="id", kind="STRING", description="Key"),
            values.Column(name="note", kind="STRING"),
        ),
    )
    first = fingerprints.fingerprint(before)
    second = fingerprints.fingerprint(after)
    assert first.structure != second.structure
    assert first.meaning == second.meaning

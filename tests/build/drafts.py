# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: drafting concepts from declared facts."""

import json
from collections.abc import Mapping

import pytest

from groundwork.build import drafts
from groundwork.core import errors
from groundwork.core import values
from tests.build import fakes

SECRET = "ana@acme.example"


def secretive() -> values.Asset:
    """Builds a restricted asset with a sensitive, quoting column.

    Returns:
        The asset; the sensitive column's description quotes a value.
    """
    return values.Asset(
        source="warehouse",
        name="acme.hr.people",
        kind="table",
        columns=(
            fakes.column("id", key=True),
            values.Column(
                "email",
                "STRING",
                description=f"Work email, such as {SECRET}.",
                sensitive=True,
            ),
            values.Column("note", "STRING", description="A | pipe."),
        ),
        description="Every employee.",
        restricted=True,
    )


def test_draft() -> None:
    """A draft carries facts, drafted text, a schema and a binding."""
    scribe = fakes.Scribe()
    concept = drafts.Drafter(scribe, "groundwork", fakes.clock).draft(
        secretive()
    )
    assert concept.path == "bigquery/acme/hr/people"
    assert concept.kind == "BigQuery Table"
    assert concept.title == "people"
    assert concept.status is values.Status.DRAFT
    assert concept.generated == values.Event("groundwork/gemini-x", fakes.NOW)
    assert concept.description == "Drafted text."
    assert concept.tags == ("sales", "orders")
    assert concept.binding == values.Binding(
        "warehouse", "table", "acme.hr.people"
    )
    assert "# Schema" in concept.body
    assert "| `id` | INT64 | key | Declared id. |" in concept.body
    assert "| `email` | STRING | sensitive | The email column. |" in (
        concept.body
    )
    assert "A \\| pipe." in concept.body
    assert len(scribe.prompts) == 1


def test_sensitive() -> None:
    """Prompts and bodies never carry what a sensitive column quotes."""
    scribe = fakes.Scribe()
    concept = drafts.Drafter(scribe, "groundwork", fakes.clock).draft(
        secretive()
    )
    prompt = scribe.prompts[0]
    assert SECRET not in prompt
    assert SECRET not in concept.body
    assert "- email (STRING, sensitive)\n" in prompt
    assert "- id (INT64, key): Declared id." in prompt
    assert "row-level security" in prompt
    assert "Declared description: Every employee." in prompt


def test_batching() -> None:
    """Columns go to the writer at most fifty per prompt."""
    scribe = fakes.Scribe()
    columns = tuple(fakes.column(f"c{number}") for number in range(120))
    asset = values.Asset("warehouse", "acme.sales.wide", "table", columns)
    concept = drafts.Drafter(scribe, "groundwork", fakes.clock).draft(asset)
    listed = [prompt.count("\n- c") for prompt in scribe.prompts]
    assert listed == [50, 50, 20]
    assert scribe.schemas == [drafts.SUMMARY, drafts.COLUMNS, drafts.COLUMNS]
    assert "search tags" in scribe.prompts[0]
    assert "search tags" not in scribe.prompts[1]
    assert concept.body.count("\n| `c") == 120


def test_empty() -> None:
    """An asset without columns is still described in one call."""
    scribe = fakes.Scribe()
    asset = values.Asset(
        "warehouse",
        "acme.sales.orders",
        "table",
        references=(
            values.Reference("customer", "acme.sales.customers", "id"),
        ),
    )
    concept = drafts.Drafter(scribe, "groundwork").draft(asset)
    assert "No columns are declared." in concept.body
    assert "Columns: none declared." in scribe.prompts[0]
    assert "customer -> acme.sales.customers.id" in scribe.prompts[0]
    assert concept.generated is not None
    assert concept.generated.at.tzinfo is not None


class Terse:
    """A writer that answers with a fixed reply.

    Attributes:
        name: The model identifier.
        reply: The reply to every prompt.
    """

    def __init__(self, reply: str) -> None:
        """Creates the writer.

        Args:
            reply: The reply to every prompt.
        """
        self.name = "gemini-x"
        self.reply = reply

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Returns the fixed reply.

        Args:
            prompt: The prompt.
            schema: The schema.

        Returns:
            The reply.
        """
        del prompt, schema
        return self.reply


def test_fallback() -> None:
    """Without drafted text, the declared description is used."""
    reply = json.dumps(
        {
            "description": "",
            "tags": "sales",
            "columns": [
                {"name": "ghost", "description": "Invented."},
                "odd",
                {"name": "id", "description": 7},
            ],
        }
    )
    asset = values.Asset(
        "warehouse",
        "acme.sales.orders",
        "table",
        (values.Column("id", "INT64"),),
        description="All orders.",
    )
    concept = drafts.Drafter(Terse(reply), "groundwork").draft(asset)
    assert concept.description == "All orders."
    assert not concept.tags
    assert "ghost" not in concept.body
    bare = values.Asset("warehouse", "acme.sales.orders", "table")
    plain = drafts.Drafter(Terse('{"columns": 1}'), "groundwork").draft(bare)
    assert plain.description == "The table acme.sales.orders."


def test_invalid() -> None:
    """Replies that are not JSON objects fail the draft."""
    asset = values.Asset("warehouse", "acme.sales.orders", "table")
    for reply in ("not json", "[1]"):
        with pytest.raises(errors.Invalid, match="acme.sales.orders"):
            drafts.Drafter(Terse(reply), "groundwork").draft(asset)


def test_place() -> None:
    """Each kind of asset has its folder and OKF type."""
    cases = (
        ("log", "run/requests", "logging/run/requests", "Log Stream"),
        ("prefix", "gs://acme/raw/", "storage/acme/raw", "GCS Dataset"),
        ("document", "INE001A01036", "documents/INE001A01036", "Document"),
        (
            "view",
            "acme.sales.daily",
            "bigquery/acme/sales/daily",
            "BigQuery Table",
        ),
        ("other", "a b", "assets/a-b", "Asset"),
    )
    for kind, name, path, label in cases:
        asset = values.Asset("source", name, kind)
        assert (drafts.place(asset), drafts.kind(asset)) == (path, label)
    with pytest.raises(errors.Invalid, match="no concept ID"):
        drafts.place(values.Asset("source", "..", "table"))
    assert drafts.title(values.Asset("source", "..", "table")) == ".."


def test_helpers() -> None:
    """Text is flattened and bounded; tags are cleaned and capped."""
    assert drafts.flat(" a \n b ") == "a b"
    assert drafts.flat(3) == ""
    assert drafts.flat("abcdef", 3) == "abc"
    tags = [f"tag{number}" for number in range(12)] + ["", "TAG0"]
    assert drafts.labels(tags) == tuple(f"tag{number}" for number in range(8))
    assert drafts.batches([]) == [()]

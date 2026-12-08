# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: reading and rewriting a concept's schema table."""

from groundwork.core import values
from groundwork.watch import schema

BODY = (
    "# Orders\n\nIntro.\n\n## Schema\n\n"
    "| Column | Type | Description |\n|---|---|---|\n"
    "| `id` | INT64 | The order. |\n"
    "| `total` | NUMERIC | Sum \\| net. |\n"
    "| | | |\n"
    "\n## Notes\n\nKeep.\n"
)
COLUMNS = (
    values.Column(name="id", kind="STRING", description="Ignored."),
    values.Column(name="total", kind="NUMERIC"),
    values.Column(name="at", kind="DATE", description="When  placed."),
)


def test_columns() -> None:
    """The table's rows give each column's type."""
    assert schema.columns(BODY) == {"id": "INT64", "total": "NUMERIC"}
    assert schema.columns("# Orders\n") is None
    unclosed = "## Schema\n\n| a | b |\n|-|-|\n| `x` | T | a \\|\n"
    assert schema.rows(unclosed) == {"x": ("T", "a |")}


def test_update() -> None:
    """Rows follow the source; kept descriptions and text survive."""
    updated = schema.update(BODY, COLUMNS)
    assert schema.columns(updated) == {
        "id": "STRING",
        "total": "NUMERIC",
        "at": "DATE",
    }
    assert "| `id` | STRING | The order. |" in updated
    assert "| `at` | DATE | When placed. |" in updated
    assert updated.startswith("# Orders\n\nIntro.\n\n## Schema\n\n")
    assert updated.endswith("\n## Notes\n\nKeep.\n")
    assert schema.update(updated, COLUMNS) == updated


def test_append() -> None:
    """A body without a schema section gains one at the end."""
    updated = schema.update("# Orders\n", COLUMNS[:1])
    assert updated == (
        "# Orders\n\n## Schema\n\n"
        "| Column | Type | Description |\n|---|---|---|\n"
        "| `id` | STRING | Ignored. |\n"
    )
    assert schema.update("", COLUMNS[:1]).startswith("## Schema\n")


def test_empty() -> None:
    """A heading with no table gets one before the text that follows."""
    body = "## Schema\n\nTo be written.\n"
    updated = schema.update(body, COLUMNS[1:2])
    assert updated == (
        "## Schema\n\n"
        "| Column | Type | Description |\n|---|---|---|\n"
        "| `total` | NUMERIC |  |\n\nTo be written.\n"
    )
    assert schema.update("## Schema\n", COLUMNS[1:2]).endswith("|  |\n")


def test_drafted() -> None:
    """The table the builder drafts, notes and all, is read too."""
    drafted = (
        "# orders\n\nThe table orders.\n\n# Schema\n\n"
        "| Column | Type | Notes | Description |\n|---|---|---|---|\n"
        "| `id` | INTEGER | key |  |\n"
        "| `state` | TEXT |  | Values: 'D' means delivered |\n"
    )
    assert schema.rows(drafted) == {
        "id": ("INTEGER", ""),
        "state": ("TEXT", "Values: 'D' means delivered"),
    }
    updated = schema.update(drafted, COLUMNS[:1])
    assert updated.count("Schema") == 1
    assert schema.columns(updated) == {"id": "STRING"}

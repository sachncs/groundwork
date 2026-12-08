# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
r"""Schema: the table of columns a concept's body lists.

A concept bound to a table lists its columns under a "## Schema"
heading, one row per column with its name, type and description. The
fact lane rewrites that table when columns are added or retyped, so
it reads the table to see what changed and writes it back from the
surveyed asset, keeping each kept column's description.

The builder drafts the same table under a "# Schema" heading, with a
notes column between the type and the description. Either heading is
read, and the header row says which cell holds the type and which
the description, so watch reads what the build wrote.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.watch import schema
    >>> asset = values.Asset(
    ...     source="warehouse", name="acme.orders", kind="table",
    ...     columns=(values.Column(name="id", kind="INT64"),))
    >>> body = schema.update("# Orders\n", asset.columns)
    >>> schema.columns(body)
    {'id': 'INT64'}
"""

import re
from collections.abc import Sequence

from groundwork.core import values

HEADING = "## Schema"
TITLE = re.compile(r"^#{1,2}\s+Schema\s*$")
PIPE = re.compile(r"(?<!\\)\|")
HEADER = "| Column | Type | Description |\n|---|---|---|\n"


def section(body: str) -> tuple[int, int] | None:
    """Finds the lines the schema table occupies.

    Args:
        body: A concept's Markdown body.

    Returns:
        The index of the first table line and the index just past the
        last, or None when the body has no schema heading. The range
        is empty when the heading has no table.
    """
    lines = body.splitlines()
    for number, line in enumerate(lines):
        if not TITLE.match(line.strip()):
            continue
        start = number + 1
        while start < len(lines) and not lines[start].strip():
            start += 1
        end = start
        while end < len(lines) and lines[end].lstrip().startswith("|"):
            end += 1
        return start, end
    return None


def cells(line: str) -> list[str]:
    """Splits one table row into its trimmed cells.

    Args:
        line: A Markdown table row.

    Returns:
        The cells, with surrounding pipes and backticks removed and
        escaped pipes restored.
    """
    inner = line.strip().removeprefix("|")
    if inner.endswith("|") and not inner.endswith("\\|"):
        inner = inner[:-1]
    return [
        cell.replace("\\|", "|").strip().strip("`").strip()
        for cell in PIPE.split(inner)
    ]


def rows(body: str) -> dict[str, tuple[str, str]] | None:
    """Reads every column row of the schema table.

    Args:
        body: A concept's Markdown body.

    Returns:
        Each column's type and description, by column name, in table
        order, or None when the body has no schema heading.
    """
    found = section(body)
    if found is None:
        return None
    start, end = found
    lines = body.splitlines()
    header = (
        [cell.lower() for cell in cells(lines[start])] if start < end else []
    )
    kind = header.index("type") if "type" in header else 1
    described = header.index("description") if "description" in header else 2
    table: dict[str, tuple[str, str]] = {}
    for line in lines[start + 2 : end]:
        parts = cells(line)
        parts += [""] * (max(kind, described) + 1 - len(parts))
        if parts[0]:
            table[parts[0]] = (parts[kind], parts[described])
    return table


def columns(body: str) -> dict[str, str] | None:
    """Reads the type of every column the schema table lists.

    Args:
        body: A concept's Markdown body.

    Returns:
        Each column's type by name, or None when the body has no
        schema heading.
    """
    table = rows(body)
    if table is None:
        return None
    return {name: kind for name, (kind, _) in table.items()}


def render(
    surveyed: Sequence[values.Column], kept: dict[str, tuple[str, str]]
) -> list[str]:
    """Writes the schema table for a set of columns.

    Args:
        surveyed: The columns as the source holds them now.
        kept: The rows the table had before, by column name.

    Returns:
        The table's lines: the header, then one row per column in
        source order. A kept column keeps its description; a new one
        takes the source's own description.
    """
    lines = HEADER.splitlines()
    for column in surveyed:
        _, previous = kept.get(column.name, ("", ""))
        description = previous or column.description
        text = " ".join(description.split()).replace("|", "\\|")
        lines.append(f"| `{column.name}` | {column.kind} | {text} |")
    return lines


def update(body: str, surveyed: Sequence[values.Column]) -> str:
    """Rewrites the schema table to match the surveyed columns.

    Args:
        body: A concept's Markdown body.
        surveyed: The columns as the source holds them now.

    Returns:
        The body with the table replaced, or with a schema section
        appended when it had none. Every other line is kept.
    """
    found = section(body)
    if found is None:
        table = render(surveyed, {})
        head = body.rstrip("\n")
        prefix = head + "\n\n" if head else ""
        return prefix + HEADING + "\n\n" + "\n".join(table) + "\n"
    start, end = found
    lines = body.splitlines()
    table = render(surveyed, rows(body) or {})
    if start == end and start < len(lines):
        table = table + [""]
    rebuilt = lines[:start] + table + lines[end:]
    return "\n".join(rebuilt) + "\n"

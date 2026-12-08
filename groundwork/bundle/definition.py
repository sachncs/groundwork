# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
r"""Definition: a business term computed by SQL over many tables.

A definition is an Attested Computation concept. Its computation SQL
is the source of truth: the tables and columns it reads, and the part
each column plays, are derived from that SQL by its lineage, never
written by hand and never limited to one asset. derive traces the
SQL against the columns a source holds and records the result under
the x-groundwork-lineage extension, so the file stays valid OKF and
a reader without the source's catalog still knows what the term
reads. A concept bound to one asset keeps its x-groundwork-binding;
bindings gives either kind of concept the assets it rests on.

The recorded lineage looks like this, every list sorted and a role
left out when no column plays it:

    x-groundwork-lineage:
      source: shop
      tables:
      - customers
      - orders
      columns:
      - customers.id
      - customers.segment
      - orders.amount
      - orders.customer
      projected:
      - customers.segment
      - orders.amount

Typical use:

    >>> from groundwork.bundle import definition
    >>> from groundwork.core import values
    >>> term = values.Concept(
    ...     path="metrics/spend", kind="Attested Computation",
    ...     extensions={"runtime": "sqlite",
    ...                 "computation": "SELECT SUM(amount) FROM orders"})
    >>> traced = definition.derive(
    ...     term, definition.statement(term, "computation", None),
    ...     {"orders": ["id", "amount"]}, "shop")
    >>> definition.recorded(traced).aggregated
    ('orders.amount',)
    >>> [binding.name for binding in definition.bindings(traced)]
    ['orders']
"""

import dataclasses
import pathlib
import posixpath
from collections.abc import Iterable, Mapping

from groundwork.core import lineage
from groundwork.core import values

KEY = "x-groundwork-lineage"
COMPUTATION = "computation"
RUNTIME = "runtime"
DIALECTS = frozenset(("bigquery", "sqlite"))
LISTS = ("tables", "columns") + lineage.ROLES


def statement(
    concept: values.Concept, key: str, root: pathlib.Path | None
) -> str | None:
    """Reads the SQL a concept's computation or attester names.

    The key holds inline SQL, a file name ending in ".sql", or a
    mapping whose "resource" names one. A file is read relative to
    the concept's folder, and only when it lies inside the bundle.

    Args:
        concept: Any concept.
        key: "computation" or "attester".
        root: The bundle root, or None to skip reading files.

    Returns:
        The SQL, or None when the key is absent, names a file that
        cannot be read, or no root is given for a file.
    """
    value = concept.extensions.get(key)
    if isinstance(value, Mapping):
        value = value.get("resource")
    if not isinstance(value, str) or not value.strip():
        return None
    if not value.endswith(".sql"):
        return value
    if root is None:
        return None
    home = root.resolve()
    folder = posixpath.dirname(concept.path)
    file = (home / folder / value).resolve()
    if file.is_relative_to(home) and file.is_file():
        return file.read_text(encoding="utf-8")
    return None


def dialect(concept: values.Concept, default: str = lineage.DIALECT) -> str:
    """Names the SQL dialect a concept's statements are written in.

    Args:
        concept: Any concept.
        default: The dialect when the runtime names none known.

    Returns:
        The runtime, when it is "bigquery" or "sqlite"; else default.
    """
    runtime = concept.extensions.get(RUNTIME)
    return (
        runtime
        if isinstance(runtime, str) and runtime in DIALECTS
        else (default)
    )


def render(found: lineage.Lineage, source: str) -> dict[str, object]:
    """Writes a lineage as the x-groundwork-lineage mapping.

    Args:
        found: The traced lineage.
        source: The configured name of the source it was traced
            against, or "" when not known.

    Returns:
        The mapping, holding only YAML-native lists and strings so a
        read file compares equal to it.
    """
    parts = dataclasses.asdict(found)
    written: dict[str, object] = {"source": source} if source else {}
    for name in LISTS:
        if parts[name] or name == "tables":
            written[name] = list(parts[name])
    return written


def derive(
    concept: values.Concept,
    sql: str | None,
    catalog: Mapping[str, Iterable[str]],
    source: str = "",
) -> values.Concept:
    """Records the lineage of a definition's computation SQL.

    Args:
        concept: The definition.
        sql: Its computation SQL.
        catalog: The column names of each table the SQL may read, by
            the table's fully qualified name.
        source: The configured name of the source that holds them.

    Returns:
        The concept with x-groundwork-lineage set, or the very same
        concept when what it records is unchanged, so its file text
        is too.

    Raises:
        groundwork.core.errors.Invalid: There is no SQL, or it does
            not parse or names a table or column the catalog lacks.
    """
    found = lineage.trace(sql or "", catalog, dialect(concept))
    written = render(found, source)
    if concept.extensions.get(KEY) == written:
        return concept
    return dataclasses.replace(
        concept, extensions={**concept.extensions, KEY: written}
    )


def strings(value: object) -> tuple[str, ...] | None:
    """Reads a list of names from a recorded lineage.

    Args:
        value: The parsed value.

    Returns:
        The names, sorted, or None when the value is not a list of
        strings.
    """
    if not isinstance(value, list):
        return None
    if not all(isinstance(entry, str) for entry in value):
        return None
    return tuple(sorted(value))


def recorded(concept: values.Concept) -> lineage.Lineage | None:
    """Reads the lineage a definition's file records.

    Args:
        concept: Any concept.

    Returns:
        The tables, columns and roles recorded, or None when there is
        no record or it is not a mapping of name lists.
    """
    written = concept.extensions.get(KEY)
    if not isinstance(written, Mapping):
        return None
    parts: dict[str, tuple[str, ...]] = {}
    for name in LISTS:
        listed = strings(written.get(name, []))
        if listed is None:
            return None
        parts[name] = listed
    return lineage.Lineage(
        tables=parts["tables"],
        columns=parts["columns"],
        projected=parts["projected"],
        filtered=parts["filtered"],
        joined=parts["joined"],
        grouped=parts["grouped"],
        aggregated=parts["aggregated"],
        ordered=parts["ordered"],
    )


def bindings(concept: values.Concept) -> tuple[values.Binding, ...]:
    """Lists the assets a concept rests on.

    Args:
        concept: Any concept.

    Returns:
        A bound concept's own binding; for a definition, one table
        binding per table its recorded lineage reads, on the source
        it was traced against; otherwise none.
    """
    if concept.binding is not None:
        return (concept.binding,)
    found = recorded(concept)
    if found is None:
        return ()
    return tuple(
        values.Binding(source=origin(concept), kind="table", name=table)
        for table in found.tables
    )


def origin(concept: values.Concept) -> str:
    """Names the source a definition's lineage was traced against.

    Args:
        concept: Any concept.

    Returns:
        The source's configured name, or "" when none is recorded.
    """
    written = concept.extensions.get(KEY)
    source = written.get("source") if isinstance(written, Mapping) else None
    return source if isinstance(source, str) else ""

# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Joins: the keys that tie one asset to another, stated or proven.

A declared reference is taken as stated. Other candidates are
inferred from names: a child column named like the parent table plus
"id", such as "customer_id" for "customers.id", or a column of the
same name as a key-like parent column. An inferred candidate becomes
a draft join only when every rule holds:

    - neither side is sensitive or restricted, so no sample is read
      from data the bundle must not describe;
    - the types are compatible;
    - an integer candidate is named after the parent table, since
      small integer ranges overlap whatever they mean;
    - a sample of the child column is at least 95% contained in the
      parent column, by the source's profile;
    - the parent column is exactly unique, by the source's profile.

Anything else is rejected with its reason, and a profile the source
could not run leaves the candidate unconfirmed, never accepted.

Typical use:

    >>> from groundwork.build import joins
    >>> joins.family("INT64"), joins.family("STRING")
    ('integer', 'string')
    >>> joins.stems("acme.sales.customers")
    ('customersid', 'customerid')
"""

import dataclasses
import re
from collections.abc import Mapping, Sequence

from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values

EXTENSION = "x-groundwork-joins"
FAMILIES = (
    (
        "integer",
        (
            "INT64",
            "INT",
            "INTEGER",
            "SMALLINT",
            "BIGINT",
            "TINYINT",
            "BYTEINT",
        ),
    ),
    ("string", ("STRING", "VARCHAR", "CHAR", "TEXT")),
    ("decimal", ("NUMERIC", "BIGNUMERIC", "DECIMAL", "BIGDECIMAL")),
    ("float", ("FLOAT64", "FLOAT", "DOUBLE")),
)
MARKS = ("id", "key", "code")
SEPARATORS = re.compile(r"[_\-\s]+")


@dataclasses.dataclass(frozen=True, slots=True)
class Join:
    """A join from a child column to a parent asset's column.

    Attributes:
        column: The child column, in the asset that owns the join.
        target: The parent asset's fully qualified name.
        field: The parent column.
        origin: "declared" when the source states it, "inferred"
            when the data proved it.
    """

    column: str
    target: str
    field: str
    origin: str


@dataclasses.dataclass(frozen=True, slots=True)
class Rejection:
    """A join candidate that was not accepted, and why.

    Attributes:
        asset: The child asset's fully qualified name.
        column: The child column.
        target: The parent asset's fully qualified name.
        field: The parent column.
        reason: Why it was rejected, for people.
    """

    asset: str
    column: str
    target: str
    field: str
    reason: str


@dataclasses.dataclass(frozen=True, slots=True)
class Outcome:
    """The joins found for one asset.

    Attributes:
        accepted: The joins taken, declared first.
        rejected: The candidates refused, with reasons.
    """

    accepted: tuple[Join, ...] = ()
    rejected: tuple[Rejection, ...] = ()


def family(kind: str) -> str:
    """Names the family of a source type, for compatibility.

    Args:
        kind: The source's type name, such as "INT64".

    Returns:
        "integer", "string", "decimal" or "float" for known types;
        otherwise the upper-cased name up to any parameters.
    """
    root = kind.upper().split("(", 1)[0].split("<", 1)[0].strip()
    for name, kinds in FAMILIES:
        if root in kinds:
            return name
    return root


def norm(name: str) -> str:
    """Folds a column or table name for comparison.

    Args:
        name: The name.

    Returns:
        The name in lower case without underscores, hyphens or spaces.
    """
    return SEPARATORS.sub("", name.lower())


def stems(asset: str) -> tuple[str, ...]:
    """Lists the column names that would name a parent table.

    Args:
        asset: The parent asset's fully qualified name.

    Returns:
        The folded table name plus "id", then its singular plus
        "id", such as ("customersid", "customerid").
    """
    table = norm(re.split(r"[./]", asset)[-1])
    singular = table
    if table.endswith("ies"):
        singular = table[:-3] + "y"
    elif table.endswith("s"):
        singular = table[:-1]
    return tuple(dict.fromkeys((table + "id", singular + "id")))


def keylike(column: values.Column) -> bool:
    """Reports whether a parent column could be what others refer to.

    Args:
        column: The parent column.

    Returns:
        True for a declared key or a name ending in id, key or code.
    """
    return column.key or norm(column.name).endswith(MARKS)


def nested(column: values.Column) -> bool:
    """Reports whether a column is a field nested in a record.

    Args:
        column: The column.

    Returns:
        True when the name is a dotted path.
    """
    return "." in column.name


def named(child: values.Column, parent: values.Asset) -> bool:
    """Reports whether a child column is named after a parent table.

    Args:
        child: The child column.
        parent: The parent asset.

    Returns:
        True when the folded name is the table name plus "id".
    """
    return norm(child.name) in stems(parent.name)


def matches(
    child: values.Column, parent: values.Asset, column: values.Column
) -> bool:
    """Reports whether names make a child and parent column a pair.

    Args:
        child: The child column.
        parent: The parent asset.
        column: The parent column.

    Returns:
        True when the child is named after the parent table and the
        parent column is its "id" or has the child's name, or when
        both columns share a key-like name other than a bare "id".
    """
    if named(child, parent) and norm(column.name) in ("id", norm(child.name)):
        return True
    return (
        norm(child.name) == norm(column.name)
        and norm(column.name) != "id"
        and keylike(column)
    )


def folded(asset: values.Asset) -> dict[str, list[int]]:
    """Indexes an asset's columns by their folded names.

    Args:
        asset: The asset.

    Returns:
        The places of its columns that are not nested fields, by
        folded name, in the asset's order.
    """
    found: dict[str, list[int]] = {}
    for place, column in enumerate(asset.columns):
        if not nested(column):
            found.setdefault(norm(column.name), []).append(place)
    return found


def candidates(
    asset: values.Asset, assets: Sequence[values.Asset]
) -> list[Join]:
    """Lists the inferred join candidates for an asset.

    Columns that already carry a declared reference are skipped.
    Each parent's columns are looked up by folded name, so a wide
    source costs no more than its columns, never their pairs; the
    candidates are those matches would find, in the same order.

    Args:
        asset: The child asset.
        assets: Every asset of the same source.

    Returns:
        Each candidate as an inferred join not yet proven.
    """
    declared = {reference.column for reference in asset.references}
    parents = [parent for parent in assets if parent.name != asset.name]
    indexes = [folded(parent) for parent in parents]
    heads = [stems(parent.name) for parent in parents]
    found: list[Join] = []
    for child in asset.columns:
        if child.name in declared or nested(child):
            continue
        name = norm(child.name)
        for parent, index, roots in zip(parents, indexes, heads):
            places: set[int] = set()
            if name in roots:
                places.update(index.get("id", ()))
                places.update(index.get(name, ()))
            if name != "id":
                places.update(
                    place
                    for place in index.get(name, ())
                    if keylike(parent.columns[place])
                )
            found += [
                Join(
                    child.name,
                    parent.name,
                    parent.columns[place].name,
                    "inferred",
                )
                for place in sorted(places)
            ]
    return found


def screen(asset: values.Asset, parent: values.Asset, candidate: Join) -> str:
    """Applies the rules that need no data to one candidate.

    Args:
        asset: The child asset.
        parent: The parent asset.
        candidate: The candidate.

    Returns:
        The reason to reject it, or an empty string when the data
        must decide.
    """
    child = next(
        known for known in asset.columns if known.name == candidate.column
    )
    column = next(
        known for known in parent.columns if known.name == candidate.field
    )
    if child.sensitive or column.sensitive:
        return "a sensitive column is never sampled"
    if asset.restricted or parent.restricted:
        return "a restricted asset is never sampled"
    kinds = (family(child.kind), family(column.kind))
    if kinds[0] != kinds[1]:
        return f"types {child.kind} and {column.kind} are not compatible"
    if kinds[0] == "integer" and not named(child, parent):
        return "integer overlap is trivial unless named after the parent"
    return ""


class Joiner:
    """Finds the joins of a source's assets, proving inferred ones.

    Attributes:
        source: The source whose profile checks the data.
    """

    def __init__(self, source: seams.Source) -> None:
        """Binds the joiner to a source.

        Args:
            source: The source whose profile checks the data.
        """
        self.source = source

    def join(
        self, asset: values.Asset, assets: Sequence[values.Asset]
    ) -> Outcome:
        """Finds the joins from one asset to the others.

        Args:
            asset: The child asset.
            assets: Every asset of the same source.

        Returns:
            The declared joins, as stated, then the inferred joins
            the data proved; and every rejected candidate.
        """
        accepted = [
            Join(
                reference.column, reference.target, reference.field, "declared"
            )
            for reference in asset.references
        ]
        rejected: list[Rejection] = []
        parents = {parent.name: parent for parent in assets}
        for candidate in candidates(asset, assets):
            parent = parents[candidate.target]
            reason = screen(asset, parent, candidate) or self.prove(
                asset, parent, candidate
            )
            if reason:
                rejected.append(
                    Rejection(
                        asset.name,
                        candidate.column,
                        candidate.target,
                        candidate.field,
                        reason,
                    )
                )
            else:
                accepted.append(candidate)
        return Outcome(tuple(accepted), tuple(rejected))

    def prove(
        self, asset: values.Asset, parent: values.Asset, candidate: Join
    ) -> str:
        """Asks the source's profile to confirm one candidate.

        Args:
            asset: The child asset.
            parent: The parent asset.
            candidate: The candidate.

        Returns:
            The reason to reject it, or an empty string when the
            sample is contained and the parent is exactly unique.
        """
        contained = values.Claim(
            "containment", candidate.column, (parent.name, candidate.field)
        )
        unique = values.Claim("unique", candidate.field)
        try:
            child = self.source.profile(asset, [contained])
            if child.rows == 0:
                return "the child is empty, so containment proves nothing"
            if child.broken:
                return "under 95% of the sample is contained in the parent"
            if self.source.profile(parent, [unique]).broken:
                return "the parent column is not unique"
        except errors.Error as failure:
            return f"unconfirmed: {failure}"
        return ""


def section(accepted: Sequence[Join], paths: Mapping[str, str]) -> str:
    """Writes the "# Joins" section of a concept body.

    Args:
        accepted: The joins.
        paths: The concept ID of each asset, by fully qualified name.

    Returns:
        The section with one bullet per join, linking the parent's
        concept where the bundle has one; empty when there are none.
    """
    if not accepted:
        return ""
    lines = ["# Joins", ""]
    for join in accepted:
        target = join.target
        if join.target in paths:
            target = f"[{join.target}](/{paths[join.target]}.md)"
        status = "declared" if join.origin == "declared" else "inferred, draft"
        lines.append(
            f"- `{join.column}` -> {target} `{join.field}` ({status})"
        )
    return "\n".join(lines) + "\n"


def extension(accepted: Sequence[Join]) -> list[dict[str, str]]:
    """Writes the joins as the x-groundwork-joins extension value.

    Args:
        accepted: The joins.

    Returns:
        One mapping per join; inferred joins carry status draft.
    """
    written = []
    for join in accepted:
        entry = {
            "column": join.column,
            "target": join.target,
            "field": join.field,
            "origin": join.origin,
        }
        if join.origin == "inferred":
            entry["status"] = "draft"
        written.append(entry)
    return written

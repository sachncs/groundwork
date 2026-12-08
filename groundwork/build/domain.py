# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Domain: what the loaded packs add to a build.

A pack carries two things a build needs. Its glossary and metric
concepts are written by people, so a build publishes them into the
bundle exactly as written, each metric with its .sql and .attest.sql
files beside it: glossary/<term> and metrics/<metric>. And its
sensitivity.yaml lists column-name patterns and asset globs: a column
whose name matches a pattern is treated as sensitive in drafts and
joins even when the source did not tag it, so its description never
reaches a prompt and its values are never sampled; an asset whose
name matches a glob is treated as restricted, so it is described by
its structure only and no value or row count of its is read.

Typical use:

    >>> from groundwork.build import domain
    >>> from groundwork.core import values
    >>> asset = values.Asset(
    ...     source="warehouse", name="acme.people", kind="table",
    ...     columns=(values.Column("customer_pan", "STRING"),
    ...              values.Column("company", "STRING")))
    >>> marked = domain.mark(asset, ("pan",))
    >>> [column.sensitive for column in marked.columns]
    [True, False]
    >>> domain.restrict(asset, ("*.people",)).restricted
    True
"""

import dataclasses
import fnmatch
import re
from collections.abc import Mapping, Sequence

from groundwork.core import values
from groundwork.packs import pack

GLOSSARY = "glossary"
METRICS = "metrics"
SQL = ".sql"
ATTEST = ".attest.sql"
SEPARATORS = re.compile(r"[._\-\s]+")


@dataclasses.dataclass(frozen=True, slots=True)
class Entry:
    """One concept a pack publishes, with the files that go beside it.

    Attributes:
        pack: The name of the pack it comes from.
        path: Its concept ID in the bundle, such as "glossary/pat".
        text: The concept file, exactly as people wrote it.
        files: The text of each file written beside the concept, by
            the suffix that replaces ".md", such as ".sql".
    """

    pack: str
    path: str
    text: str
    files: Mapping[str, str] = dataclasses.field(default_factory=dict)


def rules(packs: Sequence[pack.Pack]) -> tuple[str, ...]:
    """Collects the column-name patterns the packs mark sensitive.

    Args:
        packs: The loaded packs.

    Returns:
        Every pattern under each pack's sensitivity "columns", in
        lower case, once each, in pack order.
    """
    found: dict[str, None] = {}
    for loaded in packs:
        for rule in loaded.sensitivity.columns:
            found.setdefault(rule.strip().lower())
    return tuple(found)


def globs(packs: Sequence[pack.Pack]) -> tuple[str, ...]:
    """Collects the asset globs the packs mark restricted.

    Args:
        packs: The loaded packs.

    Returns:
        Every glob under each pack's sensitivity "restricted", once
        each, in pack order.
    """
    found = (
        entry.asset
        for loaded in packs
        for entry in loaded.sensitivity.restricted
    )
    return tuple(dict.fromkeys(found))


def restrict(asset: values.Asset, patterns: Sequence[str]) -> values.Asset:
    """Marks an asset restricted when a glob matches its name.

    Case is ignored. An asset the source already restricted stays
    restricted; none is ever unrestricted.

    Args:
        asset: The asset.
        patterns: Shell-style globs over asset names, from globs.

    Returns:
        The asset marked restricted, or the very same asset when it
        already was or no glob matches.
    """
    if asset.restricted:
        return asset
    folded = asset.name.lower()
    if any(fnmatch.fnmatchcase(folded, glob.lower()) for glob in patterns):
        return dataclasses.replace(asset, restricted=True)
    return asset


def sensitive(name: str, patterns: Sequence[str]) -> bool:
    """Reports whether a column's name matches a sensitivity pattern.

    Case is ignored. A pattern matches, as a shell-style pattern such
    as "*_pan", the whole name or its last dotted part; and a pattern
    also matches any one word of the name, so "pan" marks
    "customer_pan" and "pan.number" but never "company".

    Args:
        name: The column name as the source spells it.
        patterns: The lower-case patterns, from rules.

    Returns:
        True when any pattern matches.
    """
    folded = name.lower()
    leaf = folded.rsplit(".", 1)[-1]
    words = set(SEPARATORS.split(folded))
    return any(
        pattern in words
        or fnmatch.fnmatchcase(folded, pattern)
        or fnmatch.fnmatchcase(leaf, pattern)
        for pattern in patterns
    )


def mark(asset: values.Asset, patterns: Sequence[str]) -> values.Asset:
    """Marks the columns the patterns name as sensitive.

    A column the source already marked stays sensitive; no column is
    ever unmarked.

    Args:
        asset: The asset as the source surveyed it.
        patterns: The lower-case patterns, from rules.

    Returns:
        The asset with matching columns marked, or the very same
        asset when no column changed.
    """
    columns = tuple(
        (
            dataclasses.replace(column, sensitive=True)
            if not column.sensitive and sensitive(column.name, patterns)
            else column
        )
        for column in asset.columns
    )
    if columns == asset.columns:
        return asset
    return dataclasses.replace(asset, columns=columns)


def entries(loaded: pack.Pack) -> list[Entry]:
    """Reads the concepts one pack publishes into the bundle.

    Args:
        loaded: The loaded pack.

    Returns:
        Its glossary concepts under glossary/, then its metrics under
        metrics/, each metric with its computation as ".sql" and its
        attester as ".attest.sql". The text is the pack's own.

    Raises:
        OSError: A concept file cannot be read.
    """
    found = [
        Entry(
            pack=loaded.name,
            path=f"{GLOSSARY}/{file.stem}",
            text=file.read_text(encoding="utf-8"),
        )
        for file in loaded.glossary
    ]
    for name in sorted(loaded.metrics):
        metric = loaded.metrics[name]
        found.append(
            Entry(
                pack=loaded.name,
                path=f"{METRICS}/{name}",
                text=metric.concept.read_text(encoding="utf-8"),
                files={SQL: metric.computation, ATTEST: metric.attester},
            )
        )
    return found

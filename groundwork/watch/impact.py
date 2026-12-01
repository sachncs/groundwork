# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Impact: everything that depends on a changed asset.

Before a change is applied or proposed, the watcher lists who relies
on it: concepts that link to the changed concept, metrics whose
computation or attester SQL names the asset, concepts whose joins
target the changed concept, and evaluation questions whose gold SQL
names the asset. A change that touches no question needs no targeted
evaluation.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.watch import changes, impact
    >>> change = changes.Change(
    ...     kind=changes.Kind.REMOVED, source="warehouse",
    ...     asset="acme.sales.orders", concept="sales/orders")
    >>> customers = values.Concept(path="sales/customers",
    ...     kind="BigQuery Table", links=("sales/orders",))
    >>> found = impact.dependents(
    ...     change, [customers],
    ...     [("top", "SELECT * FROM `acme.sales.orders`")])
    >>> found.concepts, found.questions
    (('sales/customers',), ('top',))
"""

import dataclasses
import pathlib
import posixpath
import re
from collections.abc import Iterator, Mapping, Sequence

from groundwork.core import values
from groundwork.watch import changes

JOINS = "x-groundwork-joins"
STATEMENTS = ("computation", "attester")


@dataclasses.dataclass(frozen=True, slots=True)
class Impact:
    """Who depends on one change.

    Attributes:
        change: The change.
        concepts: The dependent concept paths, sorted, never the
            changed concept itself.
        questions: The names of the questions whose gold SQL names
            the asset, in the order given.
    """

    change: changes.Change
    concepts: tuple[str, ...] = ()
    questions: tuple[str, ...] = ()


def mentions(sql: str, name: str) -> bool:
    """Reports whether SQL names an asset.

    Backticks are ignored and case does not matter. A dotted name
    matches in full or by any trailing part of two or more segments,
    such as "sales.orders" for "acme.sales.orders", but never as part
    of a longer identifier.

    Args:
        sql: The SQL text.
        name: The asset's fully qualified name.

    Returns:
        True when the SQL names the asset.
    """
    text = sql.replace("`", "").lower()
    parts = name.lower().split(".")
    forms = {".".join(parts[start:]) for start in range(len(parts) - 1)}
    for form in forms or {name.lower()}:
        if re.search(r"(?<![\w.])" + re.escape(form) + r"(?!\w)", text):
            return True
    return False


def statements(
    concept: values.Concept, root: pathlib.Path | None
) -> Iterator[str]:
    """Yields the SQL of a metric's computation and attester.

    Each of the "computation" and "attester" keys holds inline SQL, a
    file name ending in ".sql", or a mapping whose "resource" names
    one. Files are read relative to the concept's folder, and only
    when they lie inside the bundle.

    Args:
        concept: Any concept; those that are not metrics yield none.
        root: The bundle root, or None to skip reading files.

    Yields:
        The SQL texts that could be found.
    """
    for key in STATEMENTS:
        value = concept.extensions.get(key)
        if isinstance(value, Mapping):
            value = value.get("resource")
        if not isinstance(value, str) or not value.strip():
            continue
        if not value.endswith(".sql"):
            yield value
            continue
        if root is None:
            continue
        home = root.resolve()
        folder = posixpath.dirname(concept.path)
        file = (home / folder / value).resolve()
        if file.is_relative_to(home) and file.is_file():
            yield file.read_text(encoding="utf-8")


def joined(concept: values.Concept, target: str) -> bool:
    """Reports whether a concept's joins use a target concept.

    Args:
        concept: The concept whose x-groundwork-joins to read.
        target: The changed concept's path.

    Returns:
        True when any join mapping names the target.
    """
    listed = concept.extensions.get(JOINS)
    if not isinstance(listed, (list, tuple)):
        return False
    return any(
        isinstance(join, Mapping) and join.get("target") == target
        for join in listed
    )


def dependents(
    change: changes.Change,
    concepts: Sequence[values.Concept],
    questions: Sequence[tuple[str, str]] = (),
    root: pathlib.Path | None = None,
) -> Impact:
    """Lists every concept and question that depends on a change.

    Args:
        change: The change.
        concepts: Every concept in the bundle.
        questions: Each evaluation question's name and gold SQL.
        root: The bundle root, for reading metric SQL files.

    Returns:
        The concepts that link to or join the changed concept or
        whose metric SQL names the asset, and the questions whose gold
        SQL names it. For a rename both names count.
    """
    names = [change.asset] + ([change.target] if change.target else [])
    found: set[str] = set()
    for concept in concepts:
        if concept.path == change.concept:
            continue
        if change.concept is not None and (
            change.concept in concept.links or joined(concept, change.concept)
        ):
            found.add(concept.path)
            continue
        if any(
            mentions(sql, name)
            for sql in statements(concept, root)
            for name in names
        ):
            found.add(concept.path)
    asked = tuple(
        question
        for question, sql in questions
        if any(mentions(sql, name) for name in names)
    )
    return Impact(
        change=change, concepts=tuple(sorted(found)), questions=asked
    )

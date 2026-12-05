# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Impact: everything that depends on a changed asset.

Before a change is applied or proposed, the watcher lists who relies
on it: concepts that link to the changed concept, metrics whose
computation or attester SQL reads what changed, concepts whose joins
target the changed concept, and evaluation questions whose gold SQL
reads what changed. A change that touches no question needs no
targeted evaluation.

SQL is read by its lineage, traced against the columns the bundle
records for the change's source. A change to some columns, such as a
dropped or retyped column or a broken claim, reaches only statements
that read one of them; any other change reaches every statement that
reads the asset. SQL whose lineage cannot be traced, because it does
not parse or names a table or column the bundle does not record, is
matched by name instead, so it is never silently passed over.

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

from groundwork.core import errors
from groundwork.core import lineage
from groundwork.core import values
from groundwork.watch import changes
from groundwork.watch import schema

JOINS = "x-groundwork-joins"
STATEMENTS = ("computation", "attester")


@dataclasses.dataclass(frozen=True, slots=True)
class Impact:
    """Who depends on one change.

    Attributes:
        change: The change.
        concepts: The dependent concept paths, sorted, never the
            changed concept itself.
        questions: The names of the questions whose gold SQL reads
            what changed, in the order given.
        columns: The qualified columns the change alters, sorted;
            empty when it reaches the whole asset.
    """

    change: changes.Change
    concepts: tuple[str, ...] = ()
    questions: tuple[str, ...] = ()
    columns: tuple[str, ...] = ()


class Reach:
    """What one change reaches, and whether a statement reads it.

    Attributes:
        names: The changed asset's names, lowercase; both for a
            rename.
        columns: The qualified columns the change alters, sorted, or
            none when it reaches the whole asset.
        catalog: The columns the bundle records for each table of
            the change's source, by the table's name.
        dialect: The SQL dialect statements are written in.
    """

    def __init__(
        self,
        change: changes.Change,
        concepts: Sequence[values.Concept],
        dialect: str,
    ) -> None:
        """Reads what the change alters from the bundle's records.

        Args:
            change: The change.
            concepts: Every concept in the bundle.
            dialect: The SQL dialect statements are written in.
        """
        names = [change.asset] + ([change.target] if change.target else [])
        self.names = frozenset(name.lower() for name in names)
        self.dialect = dialect
        self.catalog: dict[str, tuple[str, ...]] = {}
        changed: values.Concept | None = None
        for concept in concepts:
            binding = concept.binding
            if binding is None or binding.source != change.source:
                continue
            if concept.path == change.concept:
                changed = concept
            recorded = schema.columns(concept.body)
            if recorded is not None:
                self.catalog[binding.name] = tuple(recorded)
        self.columns = tuple(
            f"{change.asset}.{column}" for column in altered(change, changed)
        )

    def touches(self, sql: str) -> bool:
        """Reports whether a statement reads what the change alters.

        Args:
            sql: The statement.

        Returns:
            True when its lineage reads an altered column, or reads
            the asset when the whole asset is reached. When the
            lineage cannot be traced, True when the SQL names the
            asset at all.
        """
        try:
            found = lineage.trace(sql, self.catalog, self.dialect)
        except errors.Invalid:
            return any(mentions(sql, name) for name in self.names)
        if self.columns:
            wanted = {column.lower() for column in self.columns}
            return any(column.lower() in wanted for column in found.columns)
        return any(table.lower() in self.names for table in found.tables)


def altered(
    change: changes.Change, concept: values.Concept | None
) -> tuple[str, ...]:
    """Lists the columns a change alters, when only some are.

    A broken change alters the columns of its claims. A structure
    change alters the columns it drops or retypes, compared with the
    schema table the concept records, but only when it adds none:
    an added column can change what a star selects or make a bare
    column name ambiguous, so it reaches the whole asset.

    Args:
        change: The change.
        concept: The changed concept, or None when none is bound.

    Returns:
        The altered column names, sorted; none when the change
        reaches the whole asset or the columns cannot be told.
    """
    if change.kind is changes.Kind.BROKEN:
        return tuple(sorted({claim.column for claim in change.claims}))
    if change.kind is not changes.Kind.STRUCTURE:
        return ()
    if change.surveyed is None or concept is None:
        return ()
    recorded = schema.columns(concept.body)
    if recorded is None:
        return ()
    surveyed = {column.name: column.kind for column in change.surveyed.columns}
    if set(surveyed) - set(recorded):
        return ()
    return tuple(
        sorted(
            name
            for name, kind in recorded.items()
            if surveyed.get(name) != kind
        )
    )


def mentions(sql: str, name: str) -> bool:
    """Reports whether SQL names an asset, by its text alone.

    It is the fallback for SQL whose lineage cannot be traced, so it
    sees only the asset, never a column. Backticks are ignored and
    case does not matter. A dotted name matches in full or by any
    trailing part of two or more segments, such as "sales.orders" for
    "acme.sales.orders", but never as part of a longer identifier.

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
    dialect: str = lineage.DIALECT,
) -> Impact:
    """Lists every concept and question that depends on a change.

    Args:
        change: The change.
        concepts: Every concept in the bundle.
        questions: Each evaluation question's name and gold SQL.
        root: The bundle root, for reading metric SQL files.
        dialect: The SQL dialect of the metric and gold SQL.

    Returns:
        The concepts that link to or join the changed concept or
        whose metric SQL reads what changed, and the questions whose
        gold SQL reads it. For a rename both names count.
    """
    reach = Reach(change, concepts, dialect)
    found: set[str] = set()
    for concept in concepts:
        if concept.path == change.concept:
            continue
        if change.concept is not None and (
            change.concept in concept.links or joined(concept, change.concept)
        ):
            found.add(concept.path)
            continue
        if any(reach.touches(sql) for sql in statements(concept, root)):
            found.add(concept.path)
    asked = tuple(
        question for question, sql in questions if reach.touches(sql)
    )
    return Impact(
        change=change,
        concepts=tuple(sorted(found)),
        questions=asked,
        columns=reach.columns,
    )

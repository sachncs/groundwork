# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Impact: everything that depends on a changed asset.

Before a change is applied or proposed, the watcher lists who relies
on it: concepts that link to the changed concept, definitions whose
computation or attester SQL reads what changed, concepts whose joins
target the changed concept, and evaluation questions whose gold SQL
reads what changed. A change that touches no question needs no
targeted evaluation.

SQL is read by its lineage, traced against the columns the bundle
records for the change's source, in the dialect a definition's
runtime names. A change to some columns, such as a dropped or retyped
column, a broken claim or a redefined column, reaches only statements
that read one of them; any other change reaches every statement that
reads the asset. When a definition's computation cannot be traced,
because it does not parse, names a table the bundle does not
describe, or its file cannot be read, the lineage its file records
stands in, so a column change still finds every definition over many
tables that reads the column.
Other SQL that cannot be traced is matched by name instead, so it is
never silently passed over.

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
import re
from collections.abc import Mapping, Sequence

from groundwork.bundle import definition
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
        source: The configured name of the changed asset's source.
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
        self.source = change.source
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

    def touches(
        self,
        sql: str,
        dialect: str | None = None,
        known: lineage.Lineage | None = None,
    ) -> bool:
        """Reports whether a statement reads what the change alters.

        Args:
            sql: The statement.
            dialect: Its SQL dialect; by default the reach's own.
            known: The lineage to fall back on when the statement's
                cannot be traced, if any.

        Returns:
            Whether its lineage, or the known one when it cannot be
            traced, reaches the change. With neither, True when the
            SQL names the asset at all.
        """
        try:
            found = lineage.trace(sql, self.catalog, dialect or self.dialect)
        except errors.Invalid:
            if known is None:
                return any(mentions(sql, name) for name in self.names)
            found = known
        return self.within(found)

    def within(self, found: lineage.Lineage) -> bool:
        """Reports whether a lineage reaches what the change alters.

        Args:
            found: The lineage of a statement.

        Returns:
            True when it reads an altered column, or reads the asset
            when the whole asset is reached.
        """
        if self.columns:
            wanted = {column.lower() for column in self.columns}
            return any(column.lower() in wanted for column in found.columns)
        return any(table.lower() in self.names for table in found.tables)

    def reads(
        self, concept: values.Concept, root: pathlib.Path | None
    ) -> bool:
        """Reports whether a definition's SQL reads what changed.

        Its computation and attester are traced in the dialect its
        runtime names. The lineage its file records stands in for a
        computation that cannot be traced or read, when it was traced
        against the changed asset's source or names none.

        Args:
            concept: Any concept; those with no SQL read nothing.
            root: The bundle root, for reading SQL files.

        Returns:
            True when either statement reaches the change.
        """
        dialect = definition.dialect(concept, self.dialect)
        recorded = None
        if definition.origin(concept) in ("", self.source):
            recorded = definition.recorded(concept)
        for key in STATEMENTS:
            sql = definition.statement(concept, key, root)
            known = recorded if key == definition.COMPUTATION else None
            if sql is not None and self.touches(sql, dialect, known):
                return True
            if sql is None and known is not None and self.within(known):
                return True
        return False


def altered(
    change: changes.Change, concept: values.Concept | None
) -> tuple[str, ...]:
    """Lists the columns a change alters, when only some are.

    A broken change alters the columns of its claims, and a
    redefinition the columns whose values moved. A structure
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
    if change.kind is changes.Kind.REDEFINED:
        return tuple(sorted(set(change.columns)))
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
        root: The bundle root, for reading definitions' SQL files.
        dialect: The SQL dialect of the gold SQL, and of any
            definition whose runtime names none.

    Returns:
        The concepts that link to or join the changed concept or
        whose definition SQL, or its recorded lineage, reads what
        changed, and the questions whose gold SQL reads it. For a
        rename both names count.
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
        if reach.reads(concept, root):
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

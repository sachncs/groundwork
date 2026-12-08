# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Impact: everything that depends on a changed asset.

Before a change is applied or proposed, the watcher lists who relies
on it: concepts that link to the changed concept, definitions whose
computation or attester SQL reads what changed, concepts whose joins
target the changed concept, and evaluation questions whose gold SQL
reads what changed. A change that touches no question needs no
targeted evaluation.

SQL is read by its lineage, traced against the columns the bundle
records for the change's source, in the dialect a definition's
runtime names. A change to some columns, such as a dropped, renamed
or retyped column, a column whose declared description moved, a
broken claim or a redefined column, reaches only statements that
read one of them, and a renamed column only those that name it, not
a star that still reads its values. A redefined column whose codes
the sketches tell reaches only statements that may see a moved code,
not one that compares it with kept values alone. A change that
leaves every column as recorded moved only keys or references, so
it reaches no statement; any other change reaches every statement
that reads the asset. When a definition's computation cannot be
traced, because it does not parse, names a table the bundle does
not describe, or its file cannot be read, the lineage its file
records stands in, so a column change still finds every definition
over many tables that reads the column. Other SQL that cannot be
traced is matched by name instead, so it is never silently passed
over.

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
from groundwork.watch import codes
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
            empty when it reaches the whole asset or alters no
            column.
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
        whole: Whether the change reaches the whole asset rather
            than some of its columns.
        columns: The qualified columns the change alters, sorted;
            none when it reaches the whole asset or alters no
            column.
        renamed: The altered columns that kept their values under
            a new name, qualified and lowercase.
        recodings: How the codes of each redefined column moved,
            when its sketches tell, by the column qualified and
            lowercase.
        added: The columns the change adds, when it is told by the
            columns it alters, lowercase: a statement naming one
            bare may now read it instead of a column of another
            table.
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
        told = altered(change, changed)
        self.whole = told is None
        self.columns = tuple(
            f"{change.asset}.{column}" for column in told or ()
        )
        self.renamed = frozenset(
            f"{change.asset}.{column}".lower()
            for column in renamed(change, changed)
        )
        self.added = frozenset(
            column.lower() for column in added(change, changed)
        )
        self.recodings = {
            f"{change.asset}.{entry.column}".lower(): entry
            for entry in change.codes
        }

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
            traced, reaches the change, or it names an added column
            bare. With neither lineage, True when the SQL names the
            asset at all. Never, when the change alters no column.
        """
        if not self.whole:
            if not self.columns:
                return False
            if any(mentions(sql, name) for name in self.added):
                return True
        try:
            found = lineage.trace(sql, self.catalog, dialect or self.dialect)
        except errors.Invalid:
            if known is None:
                return any(mentions(sql, name) for name in self.names)
            found = known
        return self.within(found, sql, dialect or self.dialect)

    def within(
        self,
        found: lineage.Lineage,
        sql: str | None = None,
        dialect: str | None = None,
    ) -> bool:
        """Reports whether a lineage reaches what the change alters.

        Args:
            found: The lineage of a statement.
            sql: The statement's text, when it is at hand: a renamed
                column reaches it only when the text names that
                column, not when a star reads it, and a recoded one
                only when it may see the codes that moved.
            dialect: The text's SQL dialect; by default the reach's
                own.

        Returns:
            True when it reads an altered column, or reads the asset
            when the whole asset is reached.
        """
        if self.whole:
            return any(table.lower() in self.names for table in found.tables)
        wanted = {column.lower() for column in self.columns}
        for column in found.columns:
            read = column.lower()
            if read not in wanted:
                continue
            if sql is not None and not self.sees(read, found, sql, dialect):
                continue
            return True
        return False

    def sees(
        self,
        column: str,
        found: lineage.Lineage,
        sql: str,
        dialect: str | None,
    ) -> bool:
        """Reports whether a statement sees an altered column it reads.

        Args:
            column: The altered column it reads, qualified and
                lowercase.
            found: The statement's lineage.
            sql: The statement's text.
            dialect: Its SQL dialect; by default the reach's own.

        Returns:
            False when the column was renamed and the text never
            names it, or its codes moved and the statement compares
            it only with kept values; True otherwise.
        """
        if column in self.renamed:
            return named(sql, column.rsplit(".", 1)[1])
        recoding = self.recodings.get(column)
        if recoding is None:
            return True
        return codes.sees(
            sql, column, recoding, found, dialect or self.dialect
        )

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
) -> tuple[str, ...] | None:
    """Lists the columns a change alters, when it is told by columns.

    A broken change alters the columns of its claims, and a
    redefinition the columns whose values moved. A structure change
    alters the columns it drops or retypes, compared with the schema
    table the concept records, and a meaning change the columns
    whose declared description is gone or no longer what the table
    records. A structure change that only adds columns or moves
    them reaches the whole asset, since what a star selects changes;
    once a column is dropped or retyped, every star over the asset
    reads that column, so the change is told by its columns. One
    whose columns all stand as recorded changed only keys or
    references, which no statement's result depends on, so it
    alters none.

    Args:
        change: The change.
        concept: The changed concept, or None when none is bound.

    Returns:
        The altered column names, sorted, or None when the change
        reaches the whole asset or its columns cannot be told.
    """
    if change.kind is changes.Kind.BROKEN:
        return tuple(sorted({claim.column for claim in change.claims})) or None
    if change.kind is changes.Kind.REDEFINED:
        return tuple(sorted(set(change.columns))) or None
    recorded = rows(change, concept)
    if recorded is None or change.surveyed is None:
        return None
    surveyed = {column.name: column for column in change.surveyed.columns}
    gone = {name for name in recorded if name not in surveyed}
    if change.kind is changes.Kind.MEANING:
        moved = {
            name
            for name, (_, text) in recorded.items()
            if name in surveyed
            and redescribed(text, surveyed[name].description)
        }
        return tuple(sorted(gone | moved)) or None
    moved = {
        name
        for name, (kind, _) in recorded.items()
        if name in surveyed and surveyed[name].kind != kind
    }
    if gone or moved:
        return tuple(sorted(gone | moved))
    if list(recorded) != list(surveyed):
        return None
    return ()


def rows(
    change: changes.Change, concept: values.Concept | None
) -> dict[str, tuple[str, str]] | None:
    """Reads the schema table a structure or meaning change is told by.

    Args:
        change: The change.
        concept: The changed concept, or None when none is bound.

    Returns:
        Each recorded column's type and description, by name, in
        table order, or None when the change is of another kind, has
        no survey, or no schema table is recorded.
    """
    kinds = (changes.Kind.STRUCTURE, changes.Kind.MEANING)
    if change.kind not in kinds or concept is None:
        return None
    if change.surveyed is None:
        return None
    return schema.rows(concept.body)


def added(
    change: changes.Change, concept: values.Concept | None
) -> tuple[str, ...]:
    """Lists the columns a structure or meaning change adds.

    Args:
        change: The change.
        concept: The changed concept, or None when none is bound.

    Returns:
        The names of the surveyed columns the schema table does not
        record, sorted; none when the change cannot be told by
        columns.
    """
    recorded = rows(change, concept)
    if recorded is None or change.surveyed is None:
        return ()
    return tuple(
        sorted(
            column.name
            for column in change.surveyed.columns
            if column.name not in recorded
        )
    )


def renamed(
    change: changes.Change, concept: values.Concept | None
) -> tuple[str, ...]:
    """Lists the columns a structure or meaning change renames.

    A column is renamed when it is gone and the survey holds, in its
    place, a column of the same type the schema table does not
    record. Its values are still there under the new name, so only
    a statement that names it breaks; one that reads it through a
    star reads it still.

    Args:
        change: The change.
        concept: The changed concept, or None when none is bound.

    Returns:
        The recorded names of the renamed columns, sorted.
    """
    recorded = rows(change, concept)
    if recorded is None or change.surveyed is None:
        return ()
    surveyed = change.surveyed.columns
    present = {column.name for column in surveyed}
    return tuple(
        sorted(
            name
            for (name, (kind, _)), column in zip(recorded.items(), surveyed)
            if name not in present
            and column.name not in recorded
            and column.kind == kind
        )
    )


def redescribed(recorded: str, declared: str) -> bool:
    """Reports whether a column's declared description moved.

    The schema table holds the declared description on one line, or
    a drafted one when none was declared, and may cut a long one
    short, so a declared description that begins with the recorded
    text is unchanged. A column that declares none now is never
    counted: what the table holds may have been drafted.

    Args:
        recorded: The description the schema table records.
        declared: The description the source declares now.

    Returns:
        True when the source declares a description the table does
        not hold.
    """
    said = " ".join(declared.split())
    if not said:
        return False
    return not recorded or not said.startswith(recorded)


def named(sql: str, column: str) -> bool:
    """Reports whether SQL names a column, by its text alone.

    Case does not matter, and a qualified or quoted name counts,
    but never as part of a longer identifier.

    Args:
        sql: The SQL text.
        column: The column's bare name.

    Returns:
        True when the SQL names the column.
    """
    pattern = r"(?<!\w)" + re.escape(column.lower()) + r"(?!\w)"
    return re.search(pattern, sql.lower()) is not None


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

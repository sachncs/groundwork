# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Notes: the forms a concept takes when it is shown to a reader.

Retrieval hands a reader notes, not files. A note is the text one
concept shows and the columns that text covers: a column is covered
when the note names it with what it means, and a table, written
"<table>.*", once any note speaks of it. Every concept may be shown
in more than one form, the smallest first, so a small budget can
still hold it:

* a table: a brief of only the columns asked about, when some are;
  a brief of every column, each with a short description; and its
  full body;
* a definition: its title, description and SQL; and its full body.
  Both carry one compact line for each table the SQL reads, naming
  the columns the SQL names, so the definition reads on its own. A
  definition covers the columns its SQL names, not every column a
  star reads;
* any other concept: its body, covering nothing.

Sizes are whitespace tokens, the same count for every arm.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.retrieval import notes
    >>> orders = values.Asset(
    ...     source="shop", name="orders", kind="table",
    ...     columns=(values.Column("id", "INTEGER", key=True),
    ...              values.Column("status", "TEXT",
    ...                            "Order state Values: done, open")))
    >>> concept = values.Concept(
    ...     path="shop/orders", kind="SQLite Table", title="orders",
    ...     body="Every order ever placed, one row for each order.",
    ...     binding=values.Binding("shop", "table", "orders"))
    >>> scribe = notes.Scribe([orders])
    >>> first = scribe.forms(concept, {"orders.status"})[0]
    >>> print(first.text)
    ## orders
    - `status`: Order state Values: done, open
    >>> sorted(first.covers)
    ['orders.*', 'orders.status']
"""

import dataclasses
from collections.abc import Collection, Iterable, Sequence

from groundwork.bundle import definition
from groundwork.core import values

EVERY = "*"
WORDS = 16
SHORT = 8


@dataclasses.dataclass(frozen=True, slots=True)
class Note:
    """One concept as it is shown to a reader, in one form.

    Attributes:
        path: The concept ID.
        text: What the reader sees.
        covers: The columns the text covers, as "<table>.<column>",
            and each table it speaks of, as "<table>.*".
    """

    path: str
    text: str
    covers: frozenset[str] = frozenset()

    @property
    def size(self) -> int:
        """The whitespace tokens the text takes."""
        return size(self.text)


def size(text: str) -> int:
    """Counts a text's whitespace tokens.

    Args:
        text: The text.

    Returns:
        How many whitespace-separated tokens it holds.
    """
    return len(text.split())


def shorten(text: str, limit: int) -> str:
    """Keeps the first words of a text.

    Args:
        text: The text.
        limit: The most words to keep.

    Returns:
        The text's first limit words, with "..." when it was cut.
    """
    parts = text.split()
    if len(parts) <= limit:
        return " ".join(parts)
    return " ".join(parts[:limit]) + " ..."


def named(text: str, column: str) -> bool:
    """Reports whether a text names a column as a whole name.

    Args:
        text: The text, such as SQL.
        column: The column's name.

    Returns:
        True when the name appears, in any case, with no letter,
        digit or underscore on either side. No pattern is compiled,
        so a table of thousands of columns costs no more than
        reading its text once per column.
    """
    lowered, wanted = text.lower(), column.lower()
    start = lowered.find(wanted)
    while start >= 0:
        end = start + len(wanted)
        if not (start and word(lowered[start - 1])) and not (
            end < len(lowered) and word(lowered[end])
        ):
            return True
        start = lowered.find(wanted, start + 1)
    return False


def word(character: str) -> bool:
    """Reports whether a character can be part of a name.

    Args:
        character: One character.

    Returns:
        True for a letter, a digit or an underscore.
    """
    return character.isalnum() or character == "_"


def qualify(table: str, columns: Iterable[str]) -> frozenset[str]:
    """Names a table's columns, and the table itself, as covered.

    Args:
        table: The table's name.
        columns: Its column names.

    Returns:
        Each "<table>.<column>", and "<table>.*".
    """
    return frozenset(f"{table}.{column}" for column in columns) | {
        f"{table}.{EVERY}"
    }


class Scribe:
    """Writes each concept in the forms a reader may be shown.

    Attributes:
        assets: Each table or view the source holds, by its name.
    """

    def __init__(self, assets: Iterable[values.Asset]) -> None:
        """Binds the scribe to a source's tables.

        Args:
            assets: The source's tables and views, as a survey reads
                them.
        """
        self.assets = {asset.name: asset for asset in assets}

    def forms(
        self,
        concept: values.Concept,
        focus: Collection[str] | None = None,
    ) -> tuple[Note, ...]:
        """Writes a concept in each form it may be shown in.

        Args:
            concept: The concept.
            focus: The columns asked about, as "<table>.<column>";
                a table's smallest form shows only these. None or
                empty for no such form.

        Returns:
            The forms, the smallest first, each distinct.
        """
        binding = concept.binding
        if binding is not None and binding.name in self.assets:
            found = self.table(concept, self.assets[binding.name], focus)
        elif definition.recorded(concept) is not None:
            found = self.definition(concept)
        else:
            found = [Note(concept.path, concept.body.strip())]
        unique = {note.text: note for note in found if note.text}
        return tuple(sorted(unique.values(), key=lambda note: note.size))

    def table(
        self,
        concept: values.Concept,
        asset: values.Asset,
        focus: Collection[str] | None,
    ) -> list[Note]:
        """Writes a table's concept as briefs and in full.

        Args:
            concept: The table's concept.
            asset: The table.
            focus: The columns asked about, or None.

        Returns:
            A brief of the columns asked about when any are this
            table's, a brief of every column, and the full body.
        """
        names = [column.name for column in asset.columns]
        found = [
            self.brief(concept.path, asset, names),
            Note(
                concept.path, concept.body.strip(), qualify(asset.name, names)
            ),
        ]
        chosen = [
            name for name in names if f"{asset.name}.{name}" in (focus or ())
        ]
        if chosen:
            found.insert(0, self.brief(concept.path, asset, chosen))
        return found

    def brief(
        self, path: str, asset: values.Asset, columns: Sequence[str]
    ) -> Note:
        """Writes some of a table's columns, one short line each.

        Args:
            path: The table concept's ID.
            asset: The table.
            columns: The columns to show, in the table's order.

        Returns:
            The table's name, then each column with its key mark and
            the first WORDS words of its description.
        """
        lines = [f"## {asset.name}"]
        wanted = set(columns)
        for column in asset.columns:
            if column.name not in wanted:
                continue
            mark = " (key)" if column.key else ""
            said = shorten(column.description, WORDS)
            line = f"- `{column.name}`{mark}"
            lines.append(f"{line}: {said}" if said else line)
        return Note(path, "\n".join(lines), qualify(asset.name, columns))

    def definition(self, concept: values.Concept) -> list[Note]:
        """Writes a definition briefly and in full, with its tables.

        Args:
            concept: The definition.

        Returns:
            Its title, description and SQL, then its full body; both
            end with a compact line for each table it reads, and
            cover the columns its SQL names.
        """
        recorded = definition.recorded(concept)
        assert recorded is not None
        sql = str(concept.extensions.get(definition.COMPUTATION) or "")
        columns = [
            column
            for column in recorded.columns
            if named(sql, column.split(".", 1)[1])
        ]
        lines = [self.parent(table, columns) for table in recorded.tables]
        tail = "Reads:\n" + "\n".join(lines)
        head = f"# {concept.title}\n\n{concept.description}".strip()
        if sql:
            head += f"\n\n```sql\n{sql}\n```"
        covers = frozenset(columns) | {
            f"{table}.{EVERY}" for table in recorded.tables
        }
        return [
            Note(concept.path, f"{head}\n\n{tail}", covers),
            Note(concept.path, f"{concept.body.strip()}\n\n{tail}", covers),
        ]

    def parent(self, table: str, columns: Sequence[str]) -> str:
        """Writes one compact line for a table a definition reads.

        Args:
            table: The table's name.
            columns: The columns the definition's SQL names, as
                "<table>.<column>".

        Returns:
            "- <table>: " and each of its named columns with the
            first SHORT words of its description.
        """
        asset = self.assets.get(table)
        described = {
            column.name: column.description
            for column in (asset.columns if asset else ())
        }
        parts = []
        for qualified in columns:
            owner, name = qualified.split(".", 1)
            if owner != table:
                continue
            said = shorten(described.get(name, ""), SHORT)
            parts.append(f"`{name}` ({said})" if said else f"`{name}`")
        listed = ", ".join(parts)
        return f"- {table}: {listed}" if listed else f"- {table}"

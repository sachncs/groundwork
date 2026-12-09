# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Lookup: which column holds a value the question names.

A question often names a value, not a column: "shops in Lisbon"
means the rows whose city is Lisbon. The lookup indexes the
values each text column holds, by their folded spelling, and finds
the runs of one to four of the question's words that are such a
value. It reads two places, and nothing else:

* the data dictionary's listed values, after "Values:" in a
  column's description;
* a sample of the distinct short text values each column holds,
  either read from the source once, when the lookup is made, or
  read back from the bundle, where a build recorded it (see
  bundle.samples), so the server never reads the source for it. A
  column the source refuses or fails to read is skipped and
  recorded with the reason, so two runs can tell whether they read
  the same columns.

No vector store and no model: an exact match of folded text.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.retrieval import lookup
    >>> shops = values.Asset(
    ...     source="shop", name="shops", kind="table",
    ...     columns=(values.Column("City", "TEXT"),
    ...              values.Column("Kind", "TEXT",
    ...                            "Values: kiosk, outlet")))
    >>> index = lookup.Lookup.listed([shops])
    >>> index.add("shops.City", ["Lisbon", "Porto"])
    >>> for match in index.find("Kiosk shops in lisbon city"):
    ...     print(match.text, match.column, match.origin)
    Kiosk shops.Kind dictionary
    lisbon shops.City database
"""

import dataclasses
import re
from collections.abc import Callable, Iterable, Mapping, Sequence

from groundwork.bundle import samples as recordings
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import texts
from groundwork.core import values
from groundwork.retrieval import terms

LIMIT = 2000
SPAN = 4
SHORTEST = 3
DICTIONARY = "dictionary"
DATABASE = "database"
LISTED = re.compile(r"Values:\s*(.*)$", re.IGNORECASE)
SPLIT = re.compile(r"[;,|()=]|\s:\s|:\s|\s-\s|\bor\b|\band\b")
TOKEN = re.compile(r"[A-Za-z0-9][\w\-/.'&]*[\w]|[A-Za-z0-9]")
SAMPLE = (
    "SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL"
    " AND typeof({column}) = 'text' AND length({column}) <= {longest}"
)


@dataclasses.dataclass(frozen=True, slots=True)
class Match:
    """A run of the question's words that a column holds as a value.

    Attributes:
        text: The words, as the question spells them.
        column: The column, as "<table>.<column>".
        origin: "dictionary" when the data dictionary lists it,
            "database" when the column's sample holds it.
    """

    text: str
    column: str
    origin: str


def fold(text: str) -> str:
    """Folds a value for matching.

    Args:
        text: A value or a run of words.

    Returns:
        It in lowercase, with surrounding quotes and spaces dropped
        and every run of spaces one space.
    """
    return " ".join(text.casefold().strip().strip("'\"").split())


def quote(name: str) -> str:
    """Quotes a table or column name as standard SQL does.

    Args:
        name: The name.

    Returns:
        The name in double quotes, any inner quote doubled.
    """
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def listed(description: str) -> list[str]:
    """Reads the values a column's description lists.

    Args:
        description: The column's description.

    Returns:
        Each listed value or meaning after "Values:", split at
        punctuation, "or" and "and", at least SHORTEST characters
        long and at most SPAN words.
    """
    found = LISTED.search(description)
    if found is None:
        return []
    parts = (fold(part) for part in SPLIT.split(found.group(1)))
    return [
        part
        for part in parts
        if len(part) >= SHORTEST and len(part.split()) <= SPAN
    ]


def listings(
    assets: Iterable[values.Asset],
) -> list[tuple[str, list[str], str]]:
    """Reads the values a data dictionary lists for each column.

    Args:
        assets: The source's tables, as a survey reads them.

    Returns:
        Each column, as "<table>.<column>", with its listed values
        and the origin "dictionary".
    """
    return [
        (f"{asset.name}.{column.name}", listed(column.description), DICTIONARY)
        for asset in assets
        for column in asset.columns
    ]


def samples(
    source: seams.Source, assets: Iterable[values.Asset], limit: int
) -> tuple[list[tuple[str, list[str], str]], dict[str, str]]:
    """Reads a sample of the distinct short values of each text column.

    Each text column is read once, for at most limit distinct values
    of at most texts.LONGEST characters. A sensitive column is never
    read, and a column the source refuses, fails or runs out of time
    to read is skipped.

    Args:
        source: The source, read-only.
        assets: Its tables, as a survey reads them.
        limit: The most distinct values read per column.

    Returns:
        Each column read, with its values and the origin "database";
        and each column skipped, as "<table>.<column>", with the
        kind of error and its message.
    """
    bounds = values.Limits(rows=limit)
    found = []
    skipped = {}
    for asset in assets:
        for column in asset.columns:
            if column.sensitive or not texts.textual(column):
                continue
            statement = SAMPLE.format(
                column=quote(column.name),
                table=quote(asset.name),
                longest=texts.LONGEST,
            )
            name = f"{asset.name}.{column.name}"
            try:
                receipt = source.query(statement, None, bounds)
            except errors.Error as failure:
                skipped[name] = f"{type(failure).__name__}: {failure}"
                continue
            read = [str(row[0]) for row in receipt.rows]
            found.append((name, read, DATABASE))
    return found, skipped


class Lookup:
    """An index of the values columns hold, by their folded spelling.

    Attributes:
        index: Each folded value with the columns that hold it and
            where each was read, in the order they were added.
        skipped: Each column that could not be read, as
            "<table>.<column>", with the reason.
    """

    def __init__(
        self,
        found: Iterable[tuple[str, Iterable[str], str]] = (),
        skipped: Mapping[str, str] | None = None,
    ) -> None:
        """Indexes values columns hold.

        Args:
            found: Each column, as "<table>.<column>", with its values
                and where they were read.
            skipped: Each column that could not be read, with the
                reason.
        """
        self.index: dict[str, dict[str, str]] = {}
        self.skipped = dict(skipped or {})
        for column, held, origin in found:
            self.add(column, held, origin)

    @classmethod
    def listed(cls, assets: Iterable[values.Asset]) -> "Lookup":
        """Makes a lookup of the values a data dictionary lists.

        Args:
            assets: The source's tables, as a survey reads them.

        Returns:
            The lookup.
        """
        return cls(listings(assets))

    @classmethod
    def recorded(
        cls,
        concepts: Iterable[values.Concept],
        assets: Iterable[values.Asset],
    ) -> "Lookup":
        """Makes a lookup of listed values and of those a bundle keeps.

        Nothing is read from a source: the sampled values are those
        a build recorded in each table's concept. A value is indexed
        only for a column its table lists and does not mark
        sensitive, so a column the bundle hides stays hidden.

        Args:
            concepts: The bundle's concepts.
            assets: The tables, as their concepts list them.

        Returns:
            The lookup; a listed value keeps its dictionary origin,
            and a recorded one has the origin "database".
        """
        tables = list(assets)
        allowed = {
            asset.name: {
                column.name for column in asset.columns if not column.sensitive
            }
            for asset in tables
        }
        found = listings(tables)
        for concept in concepts:
            if concept.binding is None:
                continue
            table = concept.binding.name
            for column, held in recordings.recorded(concept).items():
                if column in allowed.get(table, set()):
                    found.append((f"{table}.{column}", held, DATABASE))
        return cls(found)

    @classmethod
    def sample(
        cls,
        source: seams.Source,
        assets: Iterable[values.Asset],
        limit: int = LIMIT,
    ) -> "Lookup":
        """Makes a lookup of listed values and of sampled ones.

        A restricted table is neither listed nor read. No row leaves
        the process.

        Args:
            source: The source, read-only.
            assets: Its tables, as a survey reads them.
            limit: The most distinct values read per column.

        Returns:
            The lookup; a listed value keeps its dictionary origin,
            and each column the source could not read is recorded
            as skipped.
        """
        chosen = [asset for asset in assets if not asset.restricted]
        found, skipped = samples(source, chosen, limit)
        return cls(listings(chosen) + found, skipped)

    def only(self, keep: Callable[[str], bool]) -> "Lookup":
        """Makes a lookup of the columns a test keeps, and no others.

        Args:
            keep: Reports whether a column, as "<table>.<column>", is
                kept.

        Returns:
            A new lookup holding the kept columns' values, each with
            its origin, and their skipped reasons.
        """
        narrowed = Lookup(
            skipped={
                column: reason
                for column, reason in self.skipped.items()
                if keep(column)
            }
        )
        for key, holders in self.index.items():
            kept = {
                column: origin
                for column, origin in holders.items()
                if keep(column)
            }
            if kept:
                narrowed.index[key] = kept
        return narrowed

    def add(
        self, column: str, found: Iterable[str], origin: str = DATABASE
    ) -> None:
        """Indexes values a column holds.

        Args:
            column: The column, as "<table>.<column>".
            found: Its values.
            origin: Where they were read: "dictionary" or "database".
                A value already indexed for the column keeps its
                first origin.
        """
        for value in found:
            key = fold(value)
            if len(key) < SHORTEST:
                continue
            self.index.setdefault(key, {}).setdefault(column, origin)

    def find(self, question: str) -> list[Match]:
        """Finds the runs of a question's words that columns hold.

        A run of filler words alone, or of one word that is a plain
        number, is never looked up, and a run inside a longer run
        that matched is not reported again.

        Args:
            question: The question's words.

        Returns:
            Each match, in the order its run starts, the longest run
            first.
        """
        tokens = TOKEN.findall(question)
        found: list[Match] = []
        taken: set[int] = set()
        for start in range(len(tokens)):
            for width in range(min(SPAN, len(tokens) - start), 0, -1):
                places = set(range(start, start + width))
                if places <= taken:
                    break
                run = tokens[start : start + width]
                if self.idle(run):
                    continue
                holders = self.index.get(fold(" ".join(run)), {})
                found += [
                    Match(" ".join(run), column, origin)
                    for column, origin in holders.items()
                ]
                if holders:
                    taken |= places
                    break
        return found

    def idle(self, run: Sequence[str]) -> bool:
        """Reports whether a run of words is not worth looking up.

        Args:
            run: The words.

        Returns:
            True when every word is filler, or the run is one plain
            number.
        """
        if all(word.lower() in terms.STOP for word in run):
            return True
        return len(run) == 1 and terms.NUMBER.match(run[0]) is not None

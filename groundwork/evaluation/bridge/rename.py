# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Rename: a copy of a database where no name says what it holds.

A model may have seen a public suite's databases and SQL while it
was trained, and then answer from memory instead of from what it is
shown. rename makes a copy that memory cannot help with: every table
becomes t1, t2, ... and every column c1, c2, ..., numbered across the
whole database, while the rows stay the same. SQLite renames them in
place, so keys, foreign keys and indexes follow. Comparing an arm's
accuracy on the copy with its accuracy on the original shows how
much of it was memory. Part of any drop is also the meaning that
names carry and tokens do not, which is why the data dictionary is
kept: its descriptions travel with the columns they describe.

Everything that names the database is rewritten with it:

* SQL, by its syntax tree: each column a table holds becomes that
  column's token and each table its token, while aliases and the
  names of derived columns that spell an old name become neutral
  words n1, n2, ...; SQL that does not resolve is refused;
* the data dictionary, file by file and row by row, with any name
  it quotes;
* free text such as evidence: a name it quotes, a table.column it
  writes, and, when asked, a bare word that names exactly one table
  or column. Text inside single quotes is a value and is kept. This
  is approximate, as any rewrite of prose is.

For example:

    >>> from groundwork.evaluation.bridge import rename
    >>> variant = rename.Variant(
    ...     file=None, tables={"orders": "t1"},
    ...     columns={("orders", "amount"): "c2", ("orders", "id"): "c1"},
    ...     catalog={"orders": ("id", "amount")})
    >>> variant.sql("SELECT SUM(amount) AS total FROM orders")
    'SELECT SUM(n3.c2) AS total FROM t1 AS n3'
    >>> variant.words("`amount` above 'amount' in orders.amount")
    "c2 above 'amount' in t1.c2"
"""

import collections
import csv
import dataclasses
import io
import pathlib
import re
import shutil
import sqlite3
from collections.abc import Mapping

from sqlglot import errors as sqlerrors
from sqlglot import exp
from sqlglot.optimizer import qualify
from sqlglot.optimizer import scope as scopes

from groundwork.core import errors
from groundwork.core import lineage
from groundwork.sources import sqlite

FOLDER = sqlite.FOLDER
LITERAL = re.compile(r"('(?:[^']|'')*')")
QUOTED = re.compile(r"`([^`]+)`|\"([^\"]+)\"|\[([^\]]+)\]")
DOTTED = re.compile(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b")
WORD = re.compile(r"\b[A-Za-z_]\w{2,}\b")
FIELDS = ("column", "description", "values")
HOLD = "hold"


@dataclasses.dataclass(frozen=True, slots=True)
class Variant:
    """A database copy whose tables and columns are named by tokens.

    Attributes:
        file: The renamed copy; None when only text is rewritten.
        tables: Each table's token, by its lowercase name.
        columns: Each column's token, by the lowercase names of its
            table and itself.
        catalog: The original column names of each table, by its
            original name, so the original SQL resolves.
    """

    file: pathlib.Path | None
    tables: Mapping[str, str]
    columns: Mapping[tuple[str, str], str]
    catalog: Mapping[str, tuple[str, ...]]

    def neutral(self) -> dict[str, str]:
        """Names the neutral word that stands in for each old name.

        Returns:
            n1, n2, ... for every table and column name, lowercase,
            in sorted order.
        """
        names = sorted(
            set(self.tables) | {column for _, column in self.columns}
        )
        return {name: f"n{place}" for place, name in enumerate(names, 1)}

    def sql(self, text: str) -> str:
        """Rewrites one query over the original into one over the copy.

        Args:
            text: The query, in SQLite's dialect.

        Returns:
            The same query over the tokens.

        Raises:
            groundwork.core.errors.Invalid: The query does not parse,
                is not one query, or does not resolve against the
                original's tables and columns.
        """
        tree = lineage.parse(text, sqlite.DIALECT)
        schema = lineage.Catalog(self.catalog).mapping(sqlite.DIALECT)
        try:
            tree = qualify.qualify(
                tree,
                dialect=sqlite.DIALECT,
                schema=schema,
                identify=False,
                validate_qualify_columns=True,
            )
        except sqlerrors.SqlglotError as failure:
            raise errors.Invalid(f"SQL does not resolve: {failure}") from None
        done: set[int] = set()
        for scope in scopes.traverse_scope(tree):
            for column in scope.columns:
                source = scope.sources.get(column.table)
                if not isinstance(source, exp.Table):
                    continue
                key = (source.name.lower(), column.name.lower())
                if key in self.columns:
                    token = exp.to_identifier(self.columns[key])
                    column.set("this", token)
                    done.add(id(token))
        for table in tree.find_all(exp.Table):
            if table.name.lower() in self.tables:
                token = exp.to_identifier(self.tables[table.name.lower()])
                table.set("this", token)
                done.add(id(token))
        words = self.neutral()
        for identifier in list(tree.find_all(exp.Identifier)):
            spelled = identifier.name.lower()
            if id(identifier) not in done and spelled in words:
                identifier.replace(exp.to_identifier(words[spelled]))
        return tree.sql(dialect=sqlite.DIALECT)

    def unique(self) -> dict[str, str]:
        """Maps each name that means one thing to its token.

        Returns:
            Each table's token, and each column's token when no other
            table or column shares its name, by lowercase name.
        """
        counted = collections.Counter(
            [column for _, column in self.columns] + list(self.tables)
        )
        found = {
            column: token
            for (_, column), token in self.columns.items()
            if counted[column] == 1
        }
        found.update(
            (table, token)
            for table, token in self.tables.items()
            if counted[table] == 1
        )
        return found

    def words(self, text: str, bare: bool = False) -> str:
        """Rewrites the names a piece of prose writes.

        Args:
            text: The prose, such as evidence or a description.
            bare: True to rewrite a bare word that names exactly one
                table or column as well.

        Returns:
            The prose with every quoted name, every table.column and,
            when asked, every unambiguous bare name replaced by its
            token; text in single quotes is kept as is.
        """
        found = self.unique()

        def quoted(match: re.Match[str]) -> str:
            """Replaces one quoted name.

            Args:
                match: The quoted name.

            Returns:
                Its token, or the match unchanged.
            """
            name = next(group for group in match.groups() if group)
            return found.get(name.lower(), match.group(0))

        def dotted(match: re.Match[str]) -> str:
            """Replaces one table.column.

            Args:
                match: The table and column.

            Returns:
                The tokens joined by a dot, or the match unchanged.
            """
            table, column = match.group(1).lower(), match.group(2).lower()
            if (table, column) not in self.columns:
                return match.group(0)
            return f"{self.tables[table]}.{self.columns[(table, column)]}"

        def plain(match: re.Match[str]) -> str:
            """Replaces one bare word that names one thing.

            Args:
                match: The word.

            Returns:
                Its token, or the word unchanged.
            """
            return found.get(match.group(0).lower(), match.group(0))

        parts = LITERAL.split(text)
        for place in range(0, len(parts), 2):
            part = QUOTED.sub(quoted, parts[place])
            part = DOTTED.sub(dotted, part)
            parts[place] = WORD.sub(plain, part) if bare else part
        return "".join(parts)

    def dictionary(self, text: str, table: str) -> str:
        """Rewrites one table's data dictionary.

        Args:
            text: The CSV, with the columns column, description and
                values.
            table: The table's original name.

        Returns:
            The CSV with each column named by its token and each
            quoted name in its text rewritten; rows for columns the
            table lacks are dropped.
        """
        reader = csv.DictReader(io.StringIO(text))
        out = io.StringIO()
        writer = csv.DictWriter(out, FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in reader:
            column = (row.get("column") or "").strip().lower()
            token = self.columns.get((table.lower(), column))
            if token is None:
                continue
            writer.writerow(
                {
                    "column": token,
                    "description": self.words(row.get("description") or ""),
                    "values": self.words(row.get("values") or ""),
                }
            )
        return out.getvalue()


def tokens(catalog: Mapping[str, tuple[str, ...]]) -> Variant:
    """Chooses every table's and column's token.

    Args:
        catalog: The column names of each table, in table order.

    Returns:
        A variant with no file: tables numbered t1, t2, ... in name
        order, and columns c1, c2, ... across the whole database, in
        table and then column order.
    """
    tables: dict[str, str] = {}
    columns: dict[tuple[str, str], str] = {}
    for place, table in enumerate(sorted(catalog, key=str.lower), 1):
        tables[table.lower()] = f"t{place}"
        for column in catalog[table]:
            columns[(table.lower(), column.lower())] = f"c{len(columns) + 1}"
    return Variant(None, tables, columns, dict(catalog))


def apply(file: pathlib.Path, variant: Variant) -> None:
    """Renames every column and table of a database file in place.

    Each name first becomes a placeholder no table or column could
    already hold, then its token, so a token that equals an old name
    never collides with it.

    Args:
        file: The copy to rename.
        variant: The tokens.

    Raises:
        groundwork.core.errors.Invalid: SQLite refused a rename.
    """
    columns = [
        (table, column, variant.columns[(table.lower(), column.lower())])
        for table, names in variant.catalog.items()
        for column in names
    ]
    tables = [
        (table, variant.tables[table.lower()]) for table in variant.catalog
    ]
    statements = [
        f"ALTER TABLE {sqlite.quote(table)} RENAME COLUMN"
        f" {sqlite.quote(column)} TO {sqlite.quote(token + HOLD)}"
        for table, column, token in columns
    ]
    statements += [
        f"ALTER TABLE {sqlite.quote(table)} RENAME COLUMN"
        f" {sqlite.quote(token + HOLD)} TO {sqlite.quote(token)}"
        for table, _, token in columns
    ]
    statements += [
        f"ALTER TABLE {sqlite.quote(table)} RENAME TO"
        f" {sqlite.quote(token + HOLD)}"
        for table, token in tables
    ]
    statements += [
        f"ALTER TABLE {sqlite.quote(token + HOLD)} RENAME TO"
        f" {sqlite.quote(token)}"
        for _, token in tables
    ]
    connection = sqlite3.connect(file)
    try:
        for statement in statements:
            connection.execute(statement)
        connection.commit()
    except sqlite3.Error as failure:
        raise errors.Invalid(f"{file}: {failure}") from failure
    finally:
        connection.close()


def rename(file: pathlib.Path, folder: pathlib.Path) -> Variant:
    """Copies a database and names every table and column by a token.

    The original is never opened for writing. Its data dictionary is
    copied beside the copy, rewritten.

    Args:
        file: The original database file.
        folder: An empty folder for the copy; it is created.

    Returns:
        The variant, whose file is the renamed copy.

    Raises:
        groundwork.core.errors.Invalid: The file is not a database,
            it holds a view, or SQLite refused a rename.
    """
    assets = sqlite.Sqlite(file.stem, file).survey()
    views = [asset.name for asset in assets if asset.kind != "table"]
    if views:
        raise errors.Invalid(f"{file}: views cannot be renamed: {views}")
    catalog = {
        asset.name: tuple(column.name for column in asset.columns)
        for asset in assets
    }
    chosen = tokens(catalog)
    folder.mkdir(parents=True, exist_ok=True)
    copy = folder / file.name
    shutil.copyfile(file, copy)
    apply(copy, chosen)
    source = file.parent / FOLDER
    if source.is_dir():
        target = folder / FOLDER
        target.mkdir(exist_ok=True)
        for table in catalog:
            for entry in source.glob("*.csv"):
                if entry.stem.lower() == table.lower():
                    text = entry.read_text(encoding="utf-8-sig")
                    token = chosen.tables[table.lower()]
                    (target / f"{token}.csv").write_text(
                        chosen.dictionary(text, table), encoding="utf-8"
                    )
    return dataclasses.replace(chosen, file=copy)

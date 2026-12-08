# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Lineage: which columns of which tables a SQL statement reads.

Every chapter that holds SQL needs to know what the SQL touches. The
builder learns joins and filters from statements, the watcher finds
the statements a changed column breaks, and evaluation compares the
columns an answer read with the columns the gold answer read. This
module is the one reader they share.

trace parses one query, resolves every column against a schema and
follows each through common table expressions, derived tables,
subqueries and set operations back to the table it comes from. It
reports the columns by the part they play, the pairs of columns the
statement equates, its filter predicates and its output expressions.
SQL it cannot parse or resolve raises errors.Invalid: an empty
lineage always means the statement reads no column.

Typical use:

    >>> from groundwork.core import lineage
    >>> schema = {"orders": ["id", "customer", "total", "status"],
    ...           "customers": ["id", "name"]}
    >>> found = lineage.trace(
    ...     "SELECT c.name, SUM(o.total) FROM orders o "
    ...     "JOIN customers c ON o.customer = c.id "
    ...     "WHERE o.status = 'done' GROUP BY c.name", schema, "sqlite")
    >>> found.joins
    (('customers.id', 'orders.customer'),)
    >>> found.aggregated, found.filters
    (('orders.total',), ("orders.status = 'done'",))
"""

import collections
import dataclasses
import itertools
from collections.abc import Iterable, Iterator, Mapping

import sqlglot
from sqlglot import errors as sqlerrors
from sqlglot import exp
from sqlglot import schema as sqlschema
from sqlglot import tokens
from sqlglot.optimizer import qualify
from sqlglot.optimizer import scope as sqlscope

from groundwork.core import errors

DIALECT = "bigquery"
UNKNOWN = "UNKNOWN"
DEPTH = 3
# Every word of an SQL keyword. A name spelled like one is quoted when
# written, so the text parses again in any dialect.
RESERVED = frozenset(
    word.lower() for key in tokens.Tokenizer.KEYWORDS for word in key.split()
)
ROLES = (
    "projected",
    "filtered",
    "joined",
    "grouped",
    "aggregated",
    "ordered",
)


@dataclasses.dataclass(frozen=True, slots=True)
class Lineage:
    """The columns one statement reads, and the parts they play.

    Every column is named "<table>.<column>", spelled as the schema
    spells both. A role holds a column when any reference to it, or
    to an expression built from it, plays that role anywhere in the
    statement; only projected follows the flow, so it holds just the
    columns that reach the statement's output.

    Attributes:
        tables: Every table the statement reads, sorted.
        columns: Every column the statement references, sorted, in
            any role or none, such as a column a common table
            expression selects but nothing uses. Dropping any of them
            breaks the statement.
        projected: Columns that flow into the output, sorted.
        filtered: Columns in filter predicates of WHERE, HAVING,
            QUALIFY or a join condition, sorted.
        joined: Columns equated with a column of another source,
            sorted.
        grouped: Columns in GROUP BY or a window's PARTITION BY,
            sorted.
        aggregated: Columns inside an aggregate function, sorted.
        ordered: Columns in ORDER BY or a window's ORDER BY, sorted.
        joins: Each pair of columns the statement equates, as a
            sorted pair, the pairs sorted.
        filters: Each filter predicate once, in statement order, with
            every table column named in full.
        outputs: Each output expression, with every table column
            named in full; for a set operation, every branch's in
            order.
    """

    tables: tuple[str, ...] = ()
    columns: tuple[str, ...] = ()
    projected: tuple[str, ...] = ()
    filtered: tuple[str, ...] = ()
    joined: tuple[str, ...] = ()
    grouped: tuple[str, ...] = ()
    aggregated: tuple[str, ...] = ()
    ordered: tuple[str, ...] = ()
    joins: tuple[tuple[str, str], ...] = ()
    filters: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()


class Catalog:
    """The tables a statement may read, and how the schema spells them.

    Attributes:
        tables: The column names of each table, by the table's fully
            qualified name.
        names: Each table's name, by its lowercase parts.
        spellings: Each column's spelling, by its table's name and
            its lowercase name.
    """

    def __init__(self, tables: Mapping[str, Iterable[str]]) -> None:
        """Indexes the tables by their lowercase names.

        Args:
            tables: The column names of each table, by the table's
                fully qualified name.

        Raises:
            errors.Invalid: A name has more than three parts.
        """
        self.tables = {
            name: tuple(columns) for name, columns in tables.items()
        }
        self.names: dict[tuple[str, ...], str] = {}
        self.spellings: dict[tuple[str, str], str] = {}
        for name, columns in self.tables.items():
            parts = tuple(name.lower().split("."))
            if len(parts) > DEPTH:
                raise errors.Invalid(f"table {name} has too many parts")
            self.names[parts] = name
            for column in columns:
                self.spellings[(name, column.lower())] = column

    def mapping(
        self, dialect: str, tables: Iterable[str] | None = None
    ) -> sqlschema.MappingSchema:
        """Builds the schema sqlglot resolves columns against.

        Args:
            dialect: The SQL dialect the names are written in.
            tables: The tables to hold, by their full names; every
                table when None.

        Returns:
            The nested mapping schema, every column of unknown type.

        Raises:
            errors.Invalid: The table names differ in depth.
        """
        if len({len(parts) for parts in self.names}) > 1:
            raise errors.Invalid(
                "schema is inconsistent: names differ in depth"
            )
        chosen = self.tables if tables is None else set(tables)
        nested: dict[str, object] = {}
        for name, columns in self.tables.items():
            if name not in chosen:
                continue
            branch = nested
            *path, leaf = name.split(".")
            for part in path:
                child = branch.setdefault(part, {})
                assert isinstance(child, dict)
                branch = child
            branch[leaf] = {column: UNKNOWN for column in columns}
        try:
            return sqlschema.MappingSchema(nested, dialect=dialect)
        except sqlerrors.SqlglotError as error:
            raise errors.Invalid(f"schema is inconsistent: {error}") from error

    def name(self, table: exp.Table) -> str:
        """Names a table the statement reads as the schema names it.

        A reference may leave out leading parts, as "sales.orders"
        does for "acme.sales.orders", when only one table fits.

        Args:
            table: The table expression.

        Returns:
            The table's fully qualified name.

        Raises:
            errors.Invalid: No table, or more than one, fits.
        """
        parts = tuple(part.name.lower() for part in table.parts if part.name)
        if parts in self.names:
            return self.names[parts]
        fits = [
            name
            for key, name in self.names.items()
            if key[len(key) - len(parts) :] == parts
        ]
        if len(fits) != 1:
            shown = ".".join(parts)
            raise errors.Invalid(f"table {shown} is not in the schema")
        return fits[0]

    def column(self, table: str, column: str) -> str:
        """Names a column of a table as the schema spells both.

        Args:
            table: The table's fully qualified name.
            column: The column name as the statement spells it.

        Returns:
            The qualified column, "<table>.<column>".

        Raises:
            errors.Invalid: The table has no such column.
        """
        spelled = self.spellings.get((table, column.lower()))
        if spelled is None:
            raise errors.Invalid(f"column {column} is not in {table}")
        return f"{table}.{spelled}"


def guard(node: exp.Expr) -> exp.Expr:
    """Quotes every name in an expression that a keyword spells.

    Args:
        node: The expression; changed in place.

    Returns:
        The same expression, its unquoted keyword names quoted.
    """
    for identifier in node.find_all(exp.Identifier):
        if not identifier.quoted and identifier.name.lower() in RESERVED:
            identifier.set("quoted", True)
    return node


def parse(sql: str, dialect: str) -> exp.Query:
    """Parses exactly one query.

    Args:
        sql: The SQL text.
        dialect: The SQL dialect, such as "bigquery" or "sqlite".

    Returns:
        The query's syntax tree.

    Raises:
        errors.Invalid: The text does not parse, the dialect is
            unknown, or the text is not exactly one query.
    """
    try:
        trees = sqlglot.parse(sql, read=dialect)
    except (sqlerrors.SqlglotError, ValueError) as error:
        raise errors.Invalid(f"SQL does not parse: {error}") from error
    statements = [tree for tree in trees if tree is not None]
    if len(statements) != 1:
        raise errors.Invalid(f"expected one query, found {len(statements)}")
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise errors.Invalid(f"not a query: {tree.sql(dialect=dialect)}")
    return tree


def conjuncts(condition: exp.Expr | None) -> Iterator[exp.Expr]:
    """Splits a condition into the predicates joined by AND.

    Args:
        condition: The condition, or None for a missing clause.

    Yields:
        Each predicate, without enclosing parentheses.
    """
    if isinstance(condition, (exp.Where, exp.Having, exp.Qualify)):
        condition = condition.this
    if condition is None:
        return
    for predicate in (
        condition.flatten() if isinstance(condition, exp.And) else (condition,)
    ):
        inner = predicate.unnest()
        if isinstance(inner, exp.And):
            yield from conjuncts(inner)
        else:
            yield inner


class Trace:
    """Follows every column of one qualified query to its table.

    A trace walks the query's scopes once. Each column reference is
    resolved in the scope it appears in: to a table column directly,
    or through the output of a common table expression, derived
    table or set operation it reads from. What each reference
    resolves to is recorded under the roles its position gives it.

    Attributes:
        catalog: The tables the query may read.
        dialect: The dialect output text is written in.
        root: The query's outermost scope.
        scopes: Every scope, by the identity of its expression.
        owners: The scope each column reference appears in, by the
            reference's identity.
        found: The qualified columns recorded under each role.
        memo: The table columns behind each scope's output, by the
            identity of the scope's expression and the position.
    """

    def __init__(
        self, tree: exp.Query, catalog: Catalog, dialect: str
    ) -> None:
        """Builds the scopes of a qualified query.

        Args:
            tree: The query, qualified against the catalog.
            catalog: The tables the query may read.
            dialect: The dialect output text is written in.

        Raises:
            errors.Invalid: The query has no scope to trace.
        """
        root = sqlscope.build_scope(tree)
        if root is None:
            raise errors.Invalid(f"cannot trace {tree.sql(dialect=dialect)}")
        self.catalog = catalog
        self.dialect = dialect
        self.root = root
        self.scopes = {
            id(scope.expression): scope for scope in root.traverse()
        }
        self.owners = {
            id(node): scope
            for scope in root.traverse()
            for node in sqlscope.walk_in_scope(scope.expression)
            if isinstance(node, exp.Column)
        }
        self.found: dict[str, set[str]] = {role: set() for role in ROLES}
        self.memo: dict[tuple[int, int], frozenset[str]] = {}

    def run(self) -> Lineage:
        """Traces the whole query.

        Returns:
            The query's lineage.

        Raises:
            errors.Invalid: A table or column is not in the catalog.
        """
        tables: set[str] = set()
        read: set[str] = set()
        joins: set[tuple[str, str]] = set()
        filters: list[str] = []
        for scope in self.root.traverse():
            for source in scope.sources.values():
                if isinstance(source, exp.Table):
                    tables.add(self.catalog.name(source))
            for node in sqlscope.walk_in_scope(scope.expression):
                if isinstance(node, exp.Column):
                    read |= self.column(scope, node)
            self.clauses(scope, joins, filters)
            self.marks(scope)
        outputs = []
        for leaf, projections in self.leaves(self.root):
            for projection in projections:
                self.found["projected"] |= self.within(leaf, projection)
                outputs.append(self.text(leaf, projection.unalias()))
        return Lineage(
            tables=tuple(sorted(tables)),
            columns=tuple(sorted(read)),
            joins=tuple(sorted(joins)),
            filters=tuple(dict.fromkeys(filters)),
            outputs=tuple(outputs),
            **{role: tuple(sorted(self.found[role])) for role in ROLES},
        )

    def clauses(
        self,
        scope: sqlscope.Scope,
        joins: set[tuple[str, str]],
        filters: list[str],
    ) -> None:
        """Records one scope's predicates, groups and orderings.

        A predicate that equates columns of two sources is a join;
        every other predicate is a filter. Equality inside HAVING or
        QUALIFY is a filter all the same.

        Args:
            scope: The scope.
            joins: The join pairs found so far; extended in place.
            filters: The filter texts found so far; extended in place.
        """
        query = scope.expression
        joinable = [query.args.get("where")]
        joinable += [
            join.args.get("on") for join in query.args.get("joins") or []
        ]
        later = [query.args.get("having"), query.args.get("qualify")]
        for condition, equates in itertools.chain(
            ((condition, True) for condition in joinable),
            ((condition, False) for condition in later),
        ):
            for predicate in conjuncts(condition):
                pairs = self.pairs(scope, predicate) if equates else None
                if pairs is not None:
                    joins |= pairs
                    self.found["joined"] |= self.within(scope, predicate)
                    continue
                filters.append(self.text(scope, predicate))
                self.found["filtered"] |= self.within(scope, predicate)
        self.found["grouped"] |= self.within(scope, query.args.get("group"))
        self.found["ordered"] |= self.within(scope, query.args.get("order"))

    def marks(self, scope: sqlscope.Scope) -> None:
        """Records the aggregates and windows anywhere in a scope.

        Args:
            scope: The scope.
        """
        for node in sqlscope.walk_in_scope(scope.expression):
            if isinstance(node, exp.AggFunc):
                self.found["aggregated"] |= self.within(scope, node)
            if isinstance(node, exp.Window):
                partition = node.args.get("partition_by") or []
                for part in partition:
                    self.found["grouped"] |= self.within(scope, part)
                order = node.args.get("order")
                self.found["ordered"] |= self.within(scope, order)

    def pairs(
        self, scope: sqlscope.Scope, predicate: exp.Expr
    ) -> set[tuple[str, str]] | None:
        """Reads a predicate as a join, when it is one.

        Args:
            scope: The scope the predicate appears in.
            predicate: One conjunct of a condition.

        Returns:
            The pairs of table columns it equates, or None when it
            does not equate a column of one source with a column of
            another.
        """
        if not isinstance(predicate, exp.EQ):
            return None
        left, right = predicate.this, predicate.expression
        if not isinstance(left, exp.Column) or not isinstance(
            right, exp.Column
        ):
            return None
        if left.table == right.table:
            return None
        return {
            (min(one, other), max(one, other))
            for one in self.column(scope, left)
            for other in self.column(scope, right)
            if one != other
        }

    def within(
        self, scope: sqlscope.Scope, node: exp.Expr | None
    ) -> frozenset[str]:
        """Resolves every column an expression reads.

        A subquery inside the expression contributes the columns its
        output reads.

        Args:
            scope: The scope the expression appears in.
            node: The expression, or None for a missing clause.

        Returns:
            The qualified table columns.
        """
        if node is None:
            return frozenset()
        found: set[str] = set()
        for inner in sqlscope.walk_in_scope(node):
            if isinstance(inner, exp.Column):
                found |= self.column(scope, inner)
                continue
            nested = self.nested(scope, inner)
            if nested is not None:
                for leaf, projections in self.leaves(nested):
                    for projection in projections:
                        found |= self.within(leaf, projection)
        return frozenset(found)

    def nested(
        self, scope: sqlscope.Scope, node: exp.Expr
    ) -> sqlscope.Scope | None:
        """Finds the child scope an expression starts, if any.

        Args:
            scope: The scope being walked.
            node: A node met in the walk.

        Returns:
            The child scope, or None when the node starts none.
        """
        for key in (id(node), id(node.this)):
            found = self.scopes.get(key)
            if found is not None and found is not scope:
                return found
        return None

    def column(
        self, scope: sqlscope.Scope, column: exp.Column
    ) -> frozenset[str]:
        """Resolves one column reference to the table columns it reads.

        Args:
            scope: The scope the reference appears in.
            column: The reference.

        Returns:
            The qualified table columns; none for a reference to a
            source no table stands behind, such as UNNEST.

        Raises:
            errors.Invalid: The table or column is not in the catalog.
        """
        if not column.table:
            return self.output(scope, column.name)
        source = self.source(scope, column.table)
        if source is None:
            return frozenset()
        if isinstance(source, exp.Table):
            name = self.catalog.name(source)
            return frozenset({self.catalog.column(name, column.name)})
        return self.output(source, column.name)

    def source(
        self, scope: sqlscope.Scope, alias: str
    ) -> exp.Table | sqlscope.Scope | None:
        """Finds the source an alias names, looking outward.

        A correlated subquery names sources of the scopes around it,
        so the search moves out until a scope holds the alias.

        Args:
            scope: The scope the alias is used in.
            alias: The source's alias.

        Returns:
            The table or scope, or None when no scope holds it.
        """
        holder: sqlscope.Scope | None = scope
        while holder is not None:
            if alias in holder.sources:
                return holder.sources[alias]
            holder = holder.parent
        return None

    def output(self, scope: sqlscope.Scope, name: str) -> frozenset[str]:
        """Resolves one named output of a scope to table columns.

        A set operation's outputs pair by position, so the name picks
        a position and every branch's projection there counts.

        Args:
            scope: The scope whose output is read.
            name: The output's name.

        Returns:
            The qualified table columns; none when no output has
            that name.
        """
        query = scope.expression
        if not isinstance(query, exp.Query):
            return frozenset()
        names = query.named_selects
        if name not in names:
            return frozenset()
        position = names.index(name)
        key = (id(query), position)
        if key not in self.memo:
            self.memo[key] = frozenset()
            found: set[str] = set()
            for leaf, projections in self.leaves(scope):
                if position < len(projections):
                    found |= self.within(leaf, projections[position])
            self.memo[key] = frozenset(found)
        return self.memo[key]

    def leaves(
        self, scope: sqlscope.Scope
    ) -> Iterator[tuple[sqlscope.Scope, list[exp.Expr]]]:
        """Yields the SELECT scopes a scope's output comes from.

        Args:
            scope: A SELECT scope or a set operation's scope.

        Yields:
            The scope itself, or every branch of the set operation,
            each with its projections in order.
        """
        if scope.set_operation_scopes:
            for branch in scope.set_operation_scopes:
                yield from self.leaves(branch)
            return
        query = scope.expression
        if isinstance(query, exp.Query):
            yield scope, list(query.selects)

    def reads(self, scope: sqlscope.Scope) -> collections.Counter[str]:
        """Counts how often a scope and those around it read each table.

        Args:
            scope: The innermost scope.

        Returns:
            The number of sources naming each table.

        Raises:
            errors.Invalid: A table is not in the catalog.
        """
        counts: collections.Counter[str] = collections.Counter()
        holder: sqlscope.Scope | None = scope
        while holder is not None:
            for source in holder.sources.values():
                if isinstance(source, exp.Table):
                    counts[self.catalog.name(source)] += 1
            holder = holder.parent
        return counts

    def text(self, scope: sqlscope.Scope, node: exp.Expr) -> str:
        """Writes an expression with its table columns named in full.

        A column is named "<table>.<column>" when it is read straight
        from a table that the scope, with the scopes around it, reads
        only once. A table read more than once, as in a self-join,
        keeps its aliases so the reads stay apart, and a subquery
        inside the expression is written as it stands.

        Args:
            scope: The scope the expression appears in.
            node: The expression.

        Returns:
            The expression's SQL in the trace's dialect.
        """
        reads = self.reads(scope)
        copy = node.copy()
        for original, twin in zip(list(node.walk()), list(copy.walk())):
            if not isinstance(original, exp.Column) or not original.table:
                continue
            if self.owners.get(id(original)) is not scope:
                continue
            source = self.source(scope, original.table)
            if not isinstance(source, exp.Table):
                continue
            table = self.catalog.name(source)
            if reads[table] > 1:
                continue
            named = self.catalog.column(table, original.name)
            full = guard(
                exp.column(named.split(".")[-1], *table.split(".")[::-1])
            )
            if twin is copy:
                copy = full
            else:
                twin.replace(full)
        return copy.sql(dialect=self.dialect, comments=False)


def mentioned(tree: exp.Expr, catalog: Catalog) -> set[str]:
    """Lists the catalog's tables a statement names anywhere.

    Only these can hold a column it reads, so only they need be in
    the schema its columns are resolved against: a wide source then
    costs a statement no more than the tables it reads.

    Args:
        tree: The parsed statement.
        catalog: The tables it may read.

    Returns:
        The full name of each table it names that the catalog holds;
        a name the catalog lacks, such as a common table
        expression's, is left out.
    """
    found = set()
    for table in tree.find_all(exp.Table):
        try:
            found.add(catalog.name(table))
        except errors.Invalid:
            continue
    return found


def trace(
    sql: str,
    schema: Mapping[str, Iterable[str]],
    dialect: str = DIALECT,
) -> Lineage:
    """Traces the columns a query reads back to their tables.

    Args:
        sql: The text of exactly one query.
        schema: The column names of every table the query may read,
            by each table's fully qualified name. The names must all
            have the same number of parts.
        dialect: The SQL dialect, such as "bigquery" or "sqlite".

    Returns:
        The query's lineage.

    Raises:
        errors.Invalid: The SQL does not parse or is not one query;
            it names a table or column the schema lacks, or a column
            more than one table could hold; or the schema mixes name
            depths.
    """
    tree = parse(sql, dialect)
    catalog = Catalog(schema)
    try:
        qualified = qualify.qualify(
            tree,
            dialect=dialect,
            schema=catalog.mapping(dialect, mentioned(tree, catalog)),
            identify=False,
            validate_qualify_columns=True,
        )
    except sqlerrors.SqlglotError as error:
        raise errors.Invalid(f"SQL does not resolve: {error}") from error
    return Trace(qualified, catalog, dialect).run()

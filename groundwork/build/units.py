# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Units: the reusable pieces of a statement, each a query of its own.

A past query answers one question, but the pieces it is built from
answer many: the subset of rows it filters to, the path it joins
along, the ratio, bucket or arithmetic it derives, and the aggregate
it takes at a grain. extract traces a statement's lineage and lifts
each piece out as a Unit whose SQL runs on its own. The SQL is
written in one canonical form, so the same piece found in two
statements, or proposed from a data dictionary, is the same Unit.

A comparison is written with its column first and the conditions an
AND or an OR joins are sorted, so "1 = status" and "status = 1" are
one piece, as are "a IS NULL OR a = 0" and "a = 0 OR a IS NULL".

A piece is left out when it cannot stand alone or would mislead: a
predicate that holds a subquery, an aggregate or a placeholder, that
spans tables, or that only looks up rows by key; an expression over
a window or a subquery; and anything that reads a table the
statement reads twice, since its columns stay behind aliases.

Typical use:

    >>> from groundwork.build import units
    >>> schema = {"orders": ["id", "customer", "amount", "status"],
    ...           "customers": ["id", "segment"]}
    >>> found = units.extract(
    ...     "SELECT c.segment, SUM(o.amount) FROM orders o"
    ...     " JOIN customers c ON o.customer = c.id"
    ...     " WHERE o.status = 'done' GROUP BY c.segment", schema,
    ...     "sqlite")
    >>> [(unit.kind, unit.text) for unit in found]
    ... # doctest: +NORMALIZE_WHITESPACE
    [('subset', "orders.status = 'done'"),
     ('path', 'customers.id = orders.customer'),
     ('aggregate', 'SUM(orders.amount) by customers.segment')]
    >>> found[0].sql
    "SELECT * FROM orders WHERE orders.status = 'done'"
"""

import collections
import dataclasses
from collections.abc import Collection, Iterable, Mapping, Sequence

import sqlglot
from sqlglot import errors as sqlerrors
from sqlglot import exp

from groundwork.core import lineage

KINDS = ("subset", "path", "ratio", "bucket", "arithmetic", "aggregate")
# Nodes that stop a piece from standing alone as a definition.
BLOCKED = (exp.Subquery, exp.Select, exp.Window, exp.Placeholder)
ARITHMETIC = (exp.Add, exp.Sub, exp.Mul)
# Each comparison with the one that reads the same with its sides
# swapped.
MIRRORS: dict[type[exp.Expr], type[exp.Expr]] = {
    exp.EQ: exp.EQ,
    exp.NEQ: exp.NEQ,
    exp.GT: exp.LT,
    exp.LT: exp.GT,
    exp.GTE: exp.LTE,
    exp.LTE: exp.GTE,
}


@dataclasses.dataclass(frozen=True, slots=True)
class Unit:
    """One reusable piece of a statement, as a query of its own.

    Two units are the same piece when their kind and SQL are equal.

    Attributes:
        kind: "subset", "path", "ratio", "bucket", "arithmetic" or
            "aggregate".
        sql: The piece as one query, in the statement's dialect.
        text: The defining part: the predicate, the join conditions,
            or the expression, followed by its grain for an
            aggregate.
        tables: Every table the SQL reads, sorted.
        columns: The table columns the defining part reads, named
            "<table>.<column>", sorted.
        literals: The string literals the defining part holds,
            sorted.
    """

    kind: str
    sql: str
    text: str
    tables: tuple[str, ...]
    columns: tuple[str, ...]
    literals: tuple[str, ...] = ()


def parse(text: str, dialect: str) -> exp.Expr | None:
    """Reads one expression a lineage wrote.

    Args:
        text: The expression's SQL.
        dialect: The dialect it is written in.

    Returns:
        The expression, or None when it does not parse.
    """
    try:
        return sqlglot.parse_one(text, read=dialect)
    except (sqlerrors.SqlglotError, ValueError):
        return None


def qualified(column: exp.Column) -> str:
    """Names a column reference in full.

    Args:
        column: The reference, as a lineage writes it.

    Returns:
        "<table>.<column>", every part of the table's name kept.
    """
    return ".".join(part.name for part in column.parts)


def owner(column: str) -> str:
    """Names the table a qualified column belongs to.

    Args:
        column: The column, "<table>.<column>".

    Returns:
        The table's name.
    """
    return column.rsplit(".", 1)[0]


def read(node: exp.Expr, tables: Collection[str]) -> tuple[str, ...] | None:
    """Lists the table columns an expression reads.

    Args:
        node: The expression.
        tables: The names of the tables the catalog holds.

    Returns:
        The qualified columns, sorted; None when a reference is not
        to a known table, as an alias of a twice-read table is not.
    """
    found: set[str] = set()
    for column in node.find_all(exp.Column):
        name = qualified(column)
        if owner(name) not in tables or len(column.parts) < 2:
            return None
        found.add(name)
    return tuple(sorted(found))


def literals(node: exp.Expr) -> tuple[str, ...]:
    """Lists the string literals an expression holds.

    Args:
        node: The expression.

    Returns:
        Each distinct string literal, sorted.
    """
    return tuple(
        sorted(
            {
                literal.this
                for literal in node.find_all(exp.Literal)
                if literal.is_string
            }
        )
    )


def refer(table: str) -> exp.Table:
    """Writes a table's name as a table reference.

    Args:
        table: The table's fully qualified name.

    Returns:
        The reference, each part quoted when it must be or when a
        keyword spells it.
    """
    *outer, name = table.split(".")
    catalog, db = ([None, None] + outer)[-2:]
    written = lineage.guard(exp.table_(name, db=db, catalog=catalog))
    assert isinstance(written, exp.Table)  # guard returns its node.
    return written


def spell(name: str) -> exp.Column:
    """Writes a qualified column as a column reference.

    Args:
        name: The column, "<table>.<column>".

    Returns:
        The reference, naming its table in full, a part a keyword
        spells quoted.
    """
    table, field = name.rsplit(".", 1)
    written = lineage.guard(exp.column(field, *reversed(table.split("."))))
    assert isinstance(written, exp.Column)  # guard returns its node.
    return written


def condition(pairs: Iterable[tuple[str, str]]) -> exp.Expr:
    """Writes join pairs as one condition.

    Args:
        pairs: The pairs of qualified columns to equate, at least one.

    Returns:
        The equalities, sorted, joined by AND.
    """
    equalities = [
        exp.EQ(this=spell(left), expression=spell(right))
        for left, right in sorted(pairs)
    ]
    return exp.and_(*equalities)


def graph(
    pairs: Iterable[tuple[str, str]],
) -> dict[str, dict[str, set[tuple[str, str]]]]:
    """Links tables by the column pairs that join them.

    Args:
        pairs: Pairs of qualified columns a statement equates.

    Returns:
        For each table, each table it joins and the pairs between
        them; a pair within one table is left out.
    """
    links: dict[str, dict[str, set[tuple[str, str]]]] = (
        collections.defaultdict(lambda: collections.defaultdict(set))
    )
    for left, right in pairs:
        one, other = owner(left), owner(right)
        if one != other:
            links[one][other].add((left, right))
            links[other][one].add((left, right))
    return links


def walk(
    links: Mapping[str, Mapping[str, object]], start: str
) -> tuple[list[str], dict[str, str]]:
    """Walks a join graph breadth first from one table.

    Neighbours are visited in name order, so a walk is the same each
    time.

    Args:
        links: The tables each table joins, by table.
        start: The table to start from.

    Returns:
        The tables reached, in the order reached and starting with
        start, and the table each was reached from.
    """
    order = [start]
    parents: dict[str, str] = {}
    waiting = collections.deque(order)
    while waiting:
        table = waiting.popleft()
        for neighbour in sorted(links.get(table, {})):
            if neighbour != start and neighbour not in parents:
                parents[neighbour] = table
                order.append(neighbour)
                waiting.append(neighbour)
    return order, parents


def connect(
    tables: Collection[str], pairs: Iterable[tuple[str, str]]
) -> exp.Select | None:
    """Writes the FROM clause that joins tables along known pairs.

    The search starts from the first table by name and walks the
    join graph breadth first, neighbours in name order, so the same
    tables and pairs always give the same clause. Tables the walk
    passes through to reach another are joined too.

    Args:
        tables: The tables the clause must read, at least one.
        pairs: The column pairs the joins may use.

    Returns:
        A query with only its FROM and JOIN clauses set, or None when
        no path joins every table.
    """
    links = graph(pairs)
    start = min(tables)
    order, parents = walk(links, start)
    needed = {start}
    for table in tables:
        if table != start and table not in parents:
            return None
        while table not in needed:
            needed.add(table)
            table = parents[table]
    query = exp.select().from_(refer(start))
    for table in order[1:]:
        if table in needed:
            query = query.join(
                refer(table),
                on=condition(links[table][parents[table]]),
            )
    return query


def scanned(query: exp.Expr) -> tuple[str, ...]:
    """Lists the tables a written query reads.

    Args:
        query: The query.

    Returns:
        Each table's fully qualified name, sorted.
    """
    return tuple(
        sorted(
            {
                ".".join(part.name for part in table.parts)
                for table in query.find_all(exp.Table)
            }
        )
    )


def mirror(node: exp.Expr) -> exp.Expr:
    """Writes one node of an expression in its canonical order.

    Args:
        node: One node of an expression.

    Returns:
        A comparison of a value with a column, such as "1 < t.a",
        turned to read the column first, "t.a > 1"; the conditions
        an AND or an OR joins, each canonical, sorted by their SQL;
        any other node as it is.
    """
    if isinstance(node, exp.Connector):
        parts = sorted(
            (orient(part) for part in node.flatten()),
            key=lambda part: part.sql(),
        )
        joined = exp.and_ if isinstance(node, exp.And) else exp.or_
        return joined(*parts, copy=False)
    turned = MIRRORS.get(type(node))
    if turned is None:
        return node
    left, right = node.args.get("this"), node.args.get("expression")
    if (
        isinstance(left, exp.Expr)
        and isinstance(right, exp.Expr)
        and left.find(exp.Column) is None
        and right.find(exp.Column) is not None
    ):
        return turned(this=orient(right), expression=orient(left))
    return node


def orient(node: exp.Expr) -> exp.Expr:
    """Writes an expression in one canonical order.

    Args:
        node: The expression; it is left unchanged.

    Returns:
        A copy whose comparisons each read their column first and
        whose conditions under each AND and OR are sorted, so the
        same condition written two ways is written one way.
    """
    return node.copy().transform(mirror)


def subset(
    predicate: str, known: Collection[str], dialect: str, keys: Collection[str]
) -> Unit | None:
    """Lifts one filter predicate out as the subset it selects.

    Args:
        predicate: The predicate, as the lineage wrote it.
        known: The names of the tables the catalog holds.
        dialect: The SQL dialect.
        keys: The qualified key columns; a predicate on keys alone
            looks rows up and defines nothing.

    Returns:
        The subset of one table's rows, or None when the predicate
        cannot stand alone.
    """
    node = parse(predicate, dialect)
    if node is None or node.find(*BLOCKED, exp.AggFunc):
        return None
    node = orient(node)
    named = read(node, known)
    if not named or set(named) <= set(keys):
        return None
    owners = {owner(name) for name in named}
    if len(owners) != 1:
        return None
    table = owners.pop()
    query = exp.select("*").from_(refer(table)).where(node.copy())
    return Unit(
        kind="subset",
        sql=query.sql(dialect=dialect),
        text=node.sql(dialect=dialect),
        tables=(table,),
        columns=named,
        literals=literals(node),
    )


def paths(pairs: Sequence[tuple[str, str]], dialect: str) -> list[Unit]:
    """Lifts the join paths out of a statement's join pairs.

    Each set of tables the pairs connect is one path.

    Args:
        pairs: The pairs of qualified columns the statement equates.
        dialect: The SQL dialect.

    Returns:
        One path per connected set of tables, in name order.
    """
    links = graph(pairs)
    seen: set[str] = set()
    found = []
    for start in sorted(links):
        if start in seen:
            continue
        group, _ = walk(links, start)
        seen.update(group)
        joined = [
            pair
            for pair in pairs
            if owner(pair[0]) in group and owner(pair[0]) != owner(pair[1])
        ]
        query = connect(group, joined)
        assert query is not None  # The group is connected by its pairs.
        query = query.select("*")
        found.append(
            Unit(
                kind="path",
                sql=query.sql(dialect=dialect),
                text=condition(joined).sql(dialect=dialect),
                tables=scanned(query),
                columns=tuple(
                    sorted({name for pair in joined for name in pair})
                ),
            )
        )
    return found


def classify(node: exp.Expr, grain: Sequence[str]) -> str | None:
    """Names the kind of piece an output expression derives.

    A division makes a ratio even when a bucket feeds it, as a share
    of rows that meet a condition does; an expression that is itself
    a CASE is a bucket even when a ratio feeds it.

    Args:
        node: The output expression.
        grain: The columns the statement groups by.

    Returns:
        "bucket", "ratio", "arithmetic" or "aggregate", or None for
        an expression that derives nothing, such as a bare column.
    """
    root = node
    while isinstance(root, (exp.Paren, exp.Cast)):
        root = root.this
    if isinstance(root, (exp.Case, exp.If)):
        return "bucket"
    if node.find(exp.Div):
        return "ratio"
    if node.find(exp.Case, exp.If):
        return "bucket"
    if node.find(*ARITHMETIC):
        return "arithmetic"
    if node.find(exp.AggFunc) and grain:
        return "aggregate"
    return None


def expression(
    output: str,
    found: lineage.Lineage,
    known: Collection[str],
    dialect: str,
) -> Unit | None:
    """Lifts one output expression out as the value it derives.

    An aggregate keeps the statement's grain; every other kind is
    written without one, over just the tables it reads and those
    the statement joins them through.

    Args:
        output: The output expression, as the lineage wrote it.
        found: The statement's lineage.
        known: The names of the tables the catalog holds.
        dialect: The SQL dialect.

    Returns:
        The derived value, or None when the expression derives
        nothing or cannot stand alone.
    """
    node = parse(output, dialect)
    if node is None or node.find(*BLOCKED):
        return None
    node = orient(node)
    named = read(node, known)
    kind = classify(node, found.grouped) if named else None
    if kind is None or not named:
        return None
    grain = found.grouped if kind == "aggregate" else ()
    query = connect({owner(name) for name in (*named, *grain)}, found.joins)
    if query is None:
        return None
    text = node.sql(dialect=dialect)
    if grain:
        groups = [spell(name) for name in grain]
        query = query.select(*groups, node.copy()).group_by(
            *(group.copy() for group in groups)
        )
        text = text + " by " + ", ".join(grain)
    else:
        query = query.select(node.copy())
    return Unit(
        kind=kind,
        sql=query.sql(dialect=dialect),
        text=text,
        tables=scanned(query),
        columns=tuple(sorted({*named, *grain})),
        literals=literals(node),
    )


def extract(
    sql: str,
    catalog: Mapping[str, Iterable[str]],
    dialect: str = lineage.DIALECT,
    keys: Collection[str] = (),
) -> tuple[Unit, ...]:
    """Lifts every reusable piece out of one statement.

    Args:
        sql: The text of exactly one query.
        catalog: The column names of every table the query may read,
            by each table's fully qualified name.
        dialect: The SQL dialect, such as "bigquery" or "sqlite".
        keys: The qualified key columns of the catalog's tables.

    Returns:
        The subsets it filters to, the paths it joins along, then
        the values it derives, each once and in that order.

    Raises:
        groundwork.core.errors.Invalid: The SQL does not parse, is
            not one query, or names a table or column the catalog
            lacks.
    """
    found = lineage.trace(sql, catalog, dialect)
    known = frozenset(catalog)
    made: list[Unit | None] = [
        subset(predicate, known, dialect, keys) for predicate in found.filters
    ]
    made += paths(found.joins, dialect)
    made += [
        expression(output, found, known, dialect) for output in found.outputs
    ]
    return tuple(dict.fromkeys(unit for unit in made if unit is not None))

# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Graph: how a bundle's concepts reach one another.

A concept seldom answers alone. A definition reads tables, a table
joins other tables, and a phrase that names two units drafts both,
each listing the other as an alternative. The graph reads these
links from the concepts themselves, never from the source:

* expand follows one concept's links: a definition to the concepts
  of the tables its lineage reads, a table to the tables its joins
  reach, and any concept to its listed alternatives;
* route finds the shortest join path that connects some tables,
  through declared or proven joins (x-groundwork-joins) and the join
  paths mined from past queries, with the key pair of each step.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.retrieval import graph
    >>> def table(name, *joins):
    ...     return values.Concept(
    ...         path=f"shop/{name}", kind="SQLite Table", title=name,
    ...         binding=values.Binding("shop", "table", name),
    ...         extensions={graph.JOINS: [
    ...             {"column": column, "target": target, "field": field}
    ...             for column, target, field in joins]})
    >>> found = graph.Graph([
    ...     table("orders", ("customer", "customers", "id")),
    ...     table("customers", ("region", "regions", "id")),
    ...     table("regions")])
    >>> found.expand("shop/orders")
    ['shop/customers']
    >>> route = found.route(["orders", "regions"])
    >>> route.tables
    ('orders', 'customers', 'regions')
    >>> for left, right in route.keys:
    ...     print(left, "=", right)
    orders.customer = customers.id
    customers.region = regions.id
"""

import collections
import dataclasses
from collections.abc import Collection, Iterable, Mapping, Sequence

from groundwork.bundle import definition
from groundwork.core import values

JOINS = "x-groundwork-joins"
ALTERNATIVES = "x-groundwork-alternatives"


def leaders(concepts: Iterable[values.Concept]) -> list[values.Concept]:
    """Keeps the first of each set of alternatives.

    Alternatives are drafts of one phrase, such as the same filter
    over each of several columns that hold the same thing; a reader
    needs the best of them, and can expand to the rest.

    Args:
        concepts: Concepts, best first.

    Returns:
        Those that no concept kept before them lists as an
        alternative, in their order.
    """
    shadowed: set[str] = set()
    kept = []
    for concept in concepts:
        if concept.path in shadowed:
            continue
        kept.append(concept)
        listed = concept.extensions.get(ALTERNATIVES)
        if isinstance(listed, list):
            shadowed.update(str(other) for other in listed)
    return kept


@dataclasses.dataclass(frozen=True, slots=True)
class Route:
    """The join path that connects some tables.

    Attributes:
        tables: The tables asked for and those the path passes
            through, in the order the path reaches them.
        keys: Each step's key pair, as "<table>.<column>" on each
            side.
        missing: The tables asked for that no join reaches.
    """

    tables: tuple[str, ...] = ()
    keys: tuple[tuple[str, str], ...] = ()
    missing: tuple[str, ...] = ()


def joins(concept: values.Concept) -> list[tuple[str, str, str]]:
    """Reads the joins a table's concept lists.

    Args:
        concept: Any concept.

    Returns:
        Each join's own column, target table and target column, the
        target as the concept names it; Graph resolves it.
    """
    listed = concept.extensions.get(JOINS)
    if not isinstance(listed, list):
        return []
    found = []
    for entry in listed:
        if not isinstance(entry, Mapping):
            continue
        column, target, field = (
            str(entry.get(key) or "") for key in ("column", "target", "field")
        )
        if column and target and field:
            found.append((column, target, field))
    return found


def paired(found: Iterable[str]) -> tuple[str, str] | None:
    """Reads the key pair of a definition that joins two tables.

    Args:
        found: The columns its lineage joins on.

    Returns:
        The two columns, sorted, when they are one column of each of
        two tables; else None.
    """
    columns = sorted(set(found))
    if len(columns) != 2:
        return None
    left, right = columns
    if left.rsplit(".", 1)[0] == right.rsplit(".", 1)[0]:
        return None
    return left, right


def owner(column: str, tables: Collection[str]) -> str:
    """Names the table a qualified column belongs to.

    A table's name may hold dots, as "acme.sales.orders" does, and so
    may a nested field's, so the column's table is the longest known
    table whose name and a dot begin it.

    Args:
        column: A column, as "<table>.<column>".
        tables: The known tables' names.

    Returns:
        That table; for a column no known table begins, the name
        before its last dot.
    """
    best = ""
    for table in tables:
        if len(table) > len(best) and column.startswith(table + "."):
            best = table
    return best or column.rsplit(".", 1)[0]


class Graph:
    """The links among one bundle's concepts.

    Attributes:
        concepts: Each concept, by its ID.
        tables: Each table's concept ID, by the table's name.
        edges: Each table's neighbours, each with the key pair that
            joins them, the table's own column first; only tables
            some concept binds.
    """

    def __init__(self, concepts: Iterable[values.Concept]) -> None:
        """Reads the links among the concepts.

        Args:
            concepts: Every concept in the bundle.
        """
        self.concepts = {concept.path: concept for concept in concepts}
        self.tables: dict[str, str] = {}
        for concept in self.concepts.values():
            if concept.binding is not None:
                self.tables[concept.binding.name] = concept.path
        self.edges: dict[str, dict[str, tuple[str, str]]] = (
            collections.defaultdict(dict)
        )
        for concept in self.concepts.values():
            if concept.binding is not None:
                own = concept.binding.name
                for column, target, field in joins(concept):
                    known = self.resolve(target)
                    self.link(f"{own}.{column}", f"{known}.{field}")
            recorded = definition.recorded(concept)
            pair = paired(recorded.joined) if recorded else None
            if pair is not None:
                self.link(*pair)

    def resolve(self, target: str) -> str:
        """Names the known table a join's target means.

        Args:
            target: The target as a concept names it: in full, or
                with its leading parts left out, or with more of them.

        Returns:
            The known table named exactly; else the one known table
            whose name ends with the target's, or whose name the
            target's ends with; else the target's last part.
        """
        if target in self.tables:
            return target
        fits = [
            table
            for table in self.tables
            if table.endswith("." + target) or target.endswith("." + table)
        ]
        return fits[0] if len(fits) == 1 else target.rsplit(".", 1)[-1]

    def link(self, left: str, right: str) -> None:
        """Records that two columns join, each way, once.

        A join within one table, or to a table no concept binds, is
        not recorded: a path may pass only through known tables.

        Args:
            left: One column, as "<table>.<column>".
            right: The other column.
        """
        one, two = owner(left, self.tables), owner(right, self.tables)
        if one == two or not {one, two} <= self.tables.keys():
            return
        self.edges[one].setdefault(two, (left, right))
        self.edges[two].setdefault(one, (right, left))

    def expand(self, path: str) -> list[str]:
        """Follows one concept's links to the concepts they reach.

        Args:
            path: The concept's ID.

        Returns:
            The IDs of the concepts of the tables a definition reads,
            or of the tables a table joins, then its alternatives;
            each once, never itself, and only concepts that exist.
        """
        concept = self.concepts.get(path)
        if concept is None:
            return []
        reached: list[str] = []
        recorded = definition.recorded(concept)
        if recorded is not None:
            reached += [
                self.tables[table]
                for table in recorded.tables
                if table in self.tables
            ]
        if concept.binding is not None:
            reached += [
                self.tables[table]
                for table in sorted(self.edges.get(concept.binding.name, {}))
                if table in self.tables
            ]
        listed = concept.extensions.get(ALTERNATIVES)
        if isinstance(listed, list):
            reached += [
                str(other) for other in listed if str(other) in self.concepts
            ]
        return [other for other in dict.fromkeys(reached) if other != path]

    def route(
        self, tables: Sequence[str], within: Collection[str] | None = None
    ) -> Route:
        """Finds the shortest join path that connects some tables.

        The first table starts the path; each next table is joined
        by its shortest path to any table already on it.

        Args:
            tables: The tables to connect, the most wanted first.
            within: The only tables the path may pass through, such
                as those a caller may see; None for any table.

        Returns:
            The route; a table no join reaches is listed as missing.
        """
        wanted = list(dict.fromkeys(tables))
        if not wanted:
            return Route()
        reached = [wanted[0]]
        keys: list[tuple[str, str]] = []
        missing = []
        for table in wanted[1:]:
            if table in reached:
                continue
            steps = self.walk(reached, table, within)
            if steps is None:
                missing.append(table)
                continue
            for step in steps:
                keys.append(step)
                held = owner(step[1], self.tables)
                if held not in reached:
                    reached.append(held)
        return Route(tuple(reached), tuple(keys), tuple(missing))

    def walk(
        self,
        start: Sequence[str],
        goal: str,
        within: Collection[str] | None = None,
    ) -> list[tuple[str, str]] | None:
        """Finds the fewest joins from some tables to another.

        Args:
            start: The tables already on the path.
            goal: The table to reach.
            within: The only tables the path may pass through; None
                for any table.

        Returns:
            Each join's key pair, in order from the path to the goal;
            None when no join reaches it.
        """
        before: dict[str, tuple[str, tuple[str, str]] | None] = {
            table: None for table in start
        }
        frontier = collections.deque(start)
        while frontier:
            table = frontier.popleft()
            if table == goal:
                break
            for other in sorted(self.edges.get(table, {})):
                if within is not None and other not in within:
                    continue
                if other not in before:
                    before[other] = (table, self.edges[table][other])
                    frontier.append(other)
        if goal not in before:
            return None
        steps = []
        current = goal
        while (entry := before[current]) is not None:
            current, pair = entry
            steps.append(pair)
        return steps[::-1]

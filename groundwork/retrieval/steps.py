# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Steps: retrieval's steps, one call at a time, for an outside agent.

The harness drives retrieval's steps in a fixed loop. An outside
agent, a person's assistant over the server's tools or the solving
model in the evaluation, drives the very same steps itself: one call
at a time, in its own order, until it decides it has read enough.
Each call answers with an Excerpt, compact text whose last line
states the tokens it takes, so an agent that spends a budget can
count what it has read:

* search: the concepts a query finds, best first, and the columns
  whose names or dictionary words share its words;
* concept: one concept as a note: a brief of a table's columns or
  of a definition, or its full body;
* expand: the concepts one concept links to;
* values: the columns that hold a value a text names;
* joins: the shortest join path that connects some tables;
* check: whether a candidate query compiles, reading no row;
* context: the harness's own gathering for a question, run in one
  call: the notes it fills, then the schema of the tables they reach
  (see outline), both fitted into one budget as the evaluation fits
  them.

Every step that reads the bundle is handed the caller's view of it,
and shows nothing the view hides: a hidden concept, a column or a
value of a hidden table, a join path through a hidden table. Asking
for a hidden concept, or naming a hidden table, reads exactly as
asking for one that does not exist. No excerpt holds more than its
limit of tokens; a longer one is cut at a line, saying how many
lines were left out.

The server holds no survey of its sources, so it reads each table's
columns back from the Schema section of the table's concept
(tables); the dictionary's listed values are then the only values
its lookup holds, and nothing is read from a source but by check, as
the caller.

Typical use:

    >>> from groundwork.retrieval import steps
    >>> found = steps.bound("values", ["- 'Lisbon' -> customers.city"])
    >>> print(found.text)
    - 'Lisbon' -> customers.city
    [values: 7 tokens]
    >>> found.tokens
    7
"""

import dataclasses
import re
from collections.abc import Callable, Collection, Iterable, Sequence

from groundwork.core import errors
from groundwork.core import values
from groundwork.retrieval import checker as checkers
from groundwork.retrieval import harness as harnesses
from groundwork.retrieval import notes
from groundwork.retrieval import outline
from groundwork.retrieval import terms

LIMIT = 400
BUDGET = 4000
SHOWN = 10
HITS = 50
WORDS = 12
CLOSING = 3
CUT = 6
SCHEMA = "# Schema"
CELL = re.compile(r"(?<!\\)\|")
NOTHING = "nothing found"
LEAD = re.compile(r"^(?:column|table|concept)\s+", re.IGNORECASE)
# How many narrowed harnesses are kept, one per set of visible concepts.
KEPT = 32

View = Callable[[values.Concept], bool]


@dataclasses.dataclass(frozen=True, slots=True)
class Excerpt:
    """What one step shows an outside agent.

    Attributes:
        step: The step that answered: "search", "concept", "expand",
            "values", "joins", "check" or "context".
        text: The compact text, its last line stating its tokens.
        tokens: The whitespace tokens the text takes, that line
            included.
    """

    step: str
    text: str
    tokens: int


def everyone(concept: values.Concept) -> bool:
    """Lets every concept be seen; the view when no caller is named.

    Args:
        concept: Any concept.

    Returns:
        True, always.
    """
    del concept
    return True


def bound(step: str, lines: Sequence[str], limit: int = LIMIT) -> Excerpt:
    """Writes a step's lines as an excerpt of at most limit tokens.

    Args:
        step: The step's name.
        lines: What it found, one line each, best first.
        limit: The most whitespace tokens the excerpt may take.

    Returns:
        The lines that fit, then a line saying how many were left
        out when any were, then "[<step>: <n> tokens]". A first line
        too long to fit alone is cut at a word.
    """
    room = max(limit - CLOSING - CUT, 1)
    kept: list[str] = []
    used = 0
    for line in lines:
        cost = notes.size(line)
        if used + cost > room:
            if not kept:
                kept.append(notes.shorten(line, room - 1))
            left = len(lines) - len(kept)
            if left:
                kept.append(f"... {left} more lines left out")
            break
        kept.append(line)
        used += cost
    body = "\n".join(kept) or NOTHING
    tokens = notes.size(body) + CLOSING
    return Excerpt(step, f"{body}\n[{step}: {tokens} tokens]", tokens)


def cells(line: str) -> list[str]:
    """Splits one row of a Markdown table into its cells.

    Args:
        line: The row, such as "| `id` | INTEGER | key | ... |".

    Returns:
        Each cell, trimmed, its escaped pipes restored; nothing for
        a line that is not a row.
    """
    text = line.strip()
    if not text.startswith("|") or not text.endswith("|"):
        return []
    return [
        cell.strip().replace("\\|", "|") for cell in CELL.split(text)[1:-1]
    ]


def table(concept: values.Concept) -> values.Asset | None:
    """Reads a table's columns back from its concept.

    A built table's concept lists its columns in a Schema section, as
    a table of name, type, notes and description; the notes mark a
    key or a sensitive column, and a sensitive column's description
    is never written.

    Args:
        concept: Any concept.

    Returns:
        The asset the concept binds, with the columns its Schema
        section lists; None for a concept bound to nothing.
    """
    binding = concept.binding
    if binding is None:
        return None
    columns = []
    inside = False
    for line in concept.body.splitlines():
        if line.startswith("#"):
            inside = line.strip() == SCHEMA
            continue
        row = cells(line) if inside else []
        if len(row) != 4 or not row[0].startswith("`"):
            continue
        marks = {mark.strip() for mark in row[2].split(",")}
        columns.append(
            values.Column(
                row[0].strip("`"),
                row[1],
                row[3],
                key="key" in marks,
                sensitive="sensitive" in marks,
            )
        )
    return values.Asset(
        source=binding.source,
        name=binding.name,
        kind=binding.kind,
        columns=tuple(columns),
    )


def tables(concepts: Iterable[values.Concept]) -> list[values.Asset]:
    """Reads every bound concept's table back from the bundle.

    Args:
        concepts: The bundle's concepts.

    Returns:
        One asset per table, in the order first bound; when several
        concepts bind a table, the first that lists the most columns
        wins.
    """
    found: dict[str, values.Asset] = {}
    for concept in concepts:
        asset = table(concept)
        if asset is None:
            continue
        held = found.get(asset.name)
        if held is None or len(asset.columns) > len(held.columns):
            found[asset.name] = asset
    return list(found.values())


def heading(concept: values.Concept) -> str:
    """Writes one line naming a concept for an agent.

    Args:
        concept: The concept.

    Returns:
        "- <path> (<kind>) <title>: <description>", the description
        cut to its first WORDS words.
    """
    said = notes.shorten(concept.description, WORDS)
    head = f"- {concept.path} ({concept.kind}) {concept.title}".rstrip()
    return f"{head}: {said}" if said else head


def check(
    checker: checkers.Checker,
    statement: str,
    credentials: object = None,
    limit: int = LIMIT,
) -> Excerpt:
    """Runs the check step: whether a candidate query compiles.

    Args:
        checker: Compiles queries against the source, reading no
            row.
        statement: The query.
        credentials: The caller's credentials, which the source
            compiles it with.
        limit: The most tokens the excerpt may take.

    Returns:
        "compiles", or the engine's message and the names it does
        not know.
    """
    outcome = checker.check(statement, credentials)
    if outcome.valid:
        return bound("check", ["compiles"], limit)
    found = [f"does not compile: {outcome.message}"]
    if outcome.unknown:
        found.append("unknown: " + ", ".join(outcome.unknown))
    return bound("check", found, limit)


class Steps:
    """Retrieval's steps over one bundle, for an agent to call.

    Attributes:
        harness: The loop whose search, links, forms and lookup the
            steps share.
        binders: The concepts that bind each table, by its name.
        assets: Each table, with the joins the graph knows from it
            written as foreign keys (see relate).
        narrow: The harness over each set of visible concepts that
            was asked for, at most KEPT of them, the oldest dropped
            first (see harnessed).
    """

    def __init__(self, harness: harnesses.Harness) -> None:
        """Binds the steps to a harness.

        Args:
            harness: Retrieval's loop over the bundle.
        """
        self.harness = harness
        self.narrow: dict[frozenset[str], harnesses.Harness] = {}
        self.binders: dict[str, list[values.Concept]] = {}
        for concept in harness.search.concepts.values():
            if concept.binding is not None:
                self.binders.setdefault(concept.binding.name, []).append(
                    concept
                )
        keys = frozenset(
            f"{asset.name}.{column.name}"
            for asset in harness.scribe.assets.values()
            for column in asset.columns
            if column.key
        )
        self.assets = [
            dataclasses.replace(asset, references=self.relate(name, keys))
            for name, asset in harness.scribe.assets.items()
        ]

    def relate(
        self, name: str, keys: Collection[str]
    ) -> tuple[values.Reference, ...]:
        """Writes the joins the graph knows of a table as foreign keys.

        The graph keeps no direction for a join, so each is written
        once, on the side whose column refers to the other's key:
        on the table whose own column is no key when the other's
        is, else on the table whose name sorts first.

        Args:
            name: The table's name.
            keys: Every key column, as "<table>.<column>".

        Returns:
            A foreign key for each join written on this table, by
            the name of the table it joins.
        """
        found = []
        edges = self.harness.graph.edges.get(name, {})
        for other, (left, right) in sorted(edges.items()):
            if (right in keys, other) > (left in keys, name):
                found.append(
                    values.Reference(
                        left.removeprefix(f"{name}."),
                        other,
                        right.removeprefix(f"{other}."),
                    )
                )
        return tuple(found)

    def find(self, path: str, view: View) -> values.Concept:
        """Looks up a concept the caller may see.

        Args:
            path: The concept ID, or a name resolve reads.
            view: Reports whether the caller may see a concept.

        Returns:
            The concept.

        Raises:
            groundwork.core.errors.Denial: The concept is missing or
                hidden; the two are worded alike.
        """
        return self.resolve(path, view)[0]

    def resolve(
        self, path: str, view: View
    ) -> tuple[values.Concept, frozenset[str]]:
        """Looks up a concept the caller may see, by ID or by name.

        Args:
            path: The concept ID, optionally with a leading "/" or a
                trailing ".md"; or, when no concept has that ID, a
                table's name or "<table>.<column>", ignoring case, a
                leading word such as "column" and a prefix ending in
                "/".
            view: Reports whether the caller may see a concept.

        Returns:
            The concept, and the column named, as "<table>.<column>",
            when a column was.

        Raises:
            groundwork.core.errors.Denial: The concept is missing or
                hidden; the two are worded alike.
        """
        clean = path.strip().lstrip("/").removesuffix(".md")
        concept = self.harness.search.concepts.get(clean)
        if concept is not None and view(concept):
            return concept, frozenset()
        named = self.named(clean) if concept is None else None
        if named is not None and self.shown(named[0], view):
            return self.binders[named[0]][0], named[1]
        raise errors.Denial(
            f"concept {clean!r} not found; give an ID from search, a"
            " table's name or <table>.<column>"
        )

    def named(self, text: str) -> tuple[str, frozenset[str]] | None:
        """Reads a table's name, or a table's and a column's.

        Args:
            text: The name, as resolve describes it.

        Returns:
            The table's name and the column named, as
            "<table>.<column>", if any; None when no table bound to
            a concept, or no column of it, has that name.
        """
        name = LEAD.sub("", text).rsplit("/", 1)[-1].strip()
        known = {bound.lower(): bound for bound in self.binders}
        if name.lower() in known:
            return known[name.lower()], frozenset()
        head, _, tail = name.rpartition(".")
        owner = known.get(head.lower())
        asset = self.harness.scribe.assets.get(owner or "")
        if owner is None or asset is None:
            return None
        columns = {
            column.name.lower(): column.name for column in asset.columns
        }
        if tail.lower() not in columns:
            return None
        return owner, frozenset({f"{owner}.{columns[tail.lower()]}"})

    def shown(self, name: str, view: View) -> bool:
        """Reports whether the caller may see a table's columns.

        Args:
            name: The table's name.
            view: Reports whether the caller may see a concept.

        Returns:
            True when some concept binds the table and the caller
            may see every concept that does, so no column is shown
            from a concept the caller may not see.
        """
        found = self.binders.get(name, [])
        return bool(found) and all(view(concept) for concept in found)

    def harnessed(self, view: View) -> harnesses.Harness:
        """Gives the harness over the concepts a view admits.

        A step run over it is moved by nothing the view hides: not
        the rarity of a word, not a link, not a join or a value of a
        hidden table. When the view hides nothing it is the bundle's
        own harness.

        Args:
            view: Reports whether a concept may be seen.

        Returns:
            The harness over the admitted concepts, built once for
            each set of them and then reused.
        """
        concepts = self.harness.search.concepts
        seen = frozenset(path for path, each in concepts.items() if view(each))
        if len(seen) == len(concepts):
            return self.harness
        found = self.narrow.get(seen)
        if found is None:
            found = self.harness.narrowed(
                each for path, each in concepts.items() if path in seen
            )
            if len(self.narrow) >= KEPT:
                self.narrow.pop(next(iter(self.narrow)))
            self.narrow[seen] = found
        return found

    def screen(self, view: View) -> View:
        """Narrows a caller's view to what reaches no hidden table.

        Args:
            view: Reports whether the caller may see a concept.

        Returns:
            A view that admits a concept when the caller may see it
            and every table its largest form speaks of, as shown
            decides; a definition that reads a hidden table is
            hidden with it.
        """

        def admits(concept: values.Concept) -> bool:
            """Reports whether a concept and all it reaches are seen.

            Args:
                concept: Any concept.

            Returns:
                True when the caller may see it and its tables.
            """
            reached = outline.tables(self.harness.covers(concept.path))
            return view(concept) and all(
                self.shown(table, view) for table in reached
            )

        return admits

    def context(
        self, question: str, view: View = everyone, budget: int = BUDGET
    ) -> Excerpt:
        """Runs the harness for a question, in one call.

        The harness gathers over the caller's screened view alone
        (see screen and harnessed): only the concepts the caller
        sees, reaching only tables the caller sees, are weighed or
        filled, so what is hidden moves nothing that is shown. The
        notes and the schema of the tables they reach are then
        fitted into the budget together by outline.fit, the fit the
        evaluation scores. A table is reached only by a note, so
        the schema holds no table the caller does not see, and a
        join only between tables it holds.

        Args:
            question: The question, in plain words.
            view: Reports whether the caller may see a concept.
            budget: The most whitespace tokens the excerpt may take,
                its closing line included.

        Returns:
            The notes' text, in the order taken, then one compact
            CREATE TABLE line for each table they reach, with its
            key and its joins to the others.
        """
        loop = self.harnessed(self.screen(view))
        taken, drawn = outline.fit(
            lambda limit: loop.gather(question, limit).notes,
            self.assets,
            budget - CLOSING - CUT,
        )
        parts = [note.text for note in taken] + ([drawn] if drawn else [])
        return bound("context", "\n\n".join(parts).splitlines(), budget)

    def search(
        self,
        query: str,
        view: View = everyone,
        limit: int = LIMIT,
        count: int = SHOWN,
    ) -> Excerpt:
        """Runs the search step: concepts and columns by their words.

        Args:
            query: Free text, a concept ID or an asset name.
            view: Reports whether the caller may see a concept.
            limit: The most tokens the excerpt may take.
            count: The most concepts, and the most columns, shown;
                from 1 to 50.

        Returns:
            A line for each concept found, best first, then one for
            each column whose words best meet the query's.
        """
        most = min(max(count, 1), HITS)
        loop = self.harnessed(view)
        concepts = loop.search.concepts
        hits = loop.search.find(query, limit=most)
        found = [heading(concepts[hit.path]) for hit in hits]
        words = terms.extract(query).words
        scores = {
            column: loop.relevance(column, words)
            for column in loop.columns
            if self.shown(column.rsplit(".", 1)[0], view)
        }
        top = max(scores.values(), default=0.0)
        matched = sorted(
            (
                column
                for column, score in scores.items()
                if top and score / top >= harnesses.FLOOR
            ),
            key=lambda column: (-scores[column], column),
        )[:most]
        assets = loop.scribe.assets
        for column in matched:
            owner, name = column.rsplit(".", 1)
            described = {
                each.name: each.description for each in assets[owner].columns
            }
            said = notes.shorten(described.get(name, ""), WORDS)
            found.append(f"- column {column}: {said}".rstrip(": "))
        return bound("search", found, limit)

    def concept(
        self,
        path: str,
        view: View = everyone,
        full: bool = False,
        limit: int = LIMIT,
    ) -> Excerpt:
        """Runs the concept step: one concept as a note.

        Args:
            path: The concept ID, or a name resolve reads.
            view: Reports whether the caller may see a concept.
            full: True for its full body; else its smallest form: a
                brief of a table's columns, of only the column named
                when one was, or a definition's title, description
                and SQL.
            limit: The most tokens the excerpt may take.

        Returns:
            The note's text.

        Raises:
            groundwork.core.errors.Denial: The concept is missing or
                hidden.
        """
        concept, focus = self.resolve(path, view)
        forms = self.harness.scribe.forms(concept, focus)
        if not forms:
            return bound("concept", [], limit)
        chosen = forms[-1] if full else forms[0]
        return bound("concept", chosen.text.splitlines(), limit)

    def expand(
        self, path: str, view: View = everyone, limit: int = LIMIT
    ) -> Excerpt:
        """Runs the expand step: the concepts one concept links to.

        Args:
            path: The concept ID to start from.
            view: Reports whether the caller may see a concept.
            limit: The most tokens the excerpt may take.

        Returns:
            A line for each visible concept reached: the tables a
            definition reads, the tables a table joins, then its
            alternatives.

        Raises:
            groundwork.core.errors.Denial: The start is missing or
                hidden.
        """
        concept = self.find(path, view)
        concepts = self.harness.graph.concepts
        found = [
            heading(concepts[other])
            for other in self.harness.graph.expand(concept.path)
            if view(concepts[other])
        ]
        return bound("expand", found, limit)

    def joins(
        self,
        names: Sequence[str],
        view: View = everyone,
        limit: int = LIMIT,
    ) -> Excerpt:
        """Runs the joins step: the path that connects some tables.

        Args:
            names: The tables to connect, the most wanted first, in
                any case.
            view: Reports whether the caller may see a concept; the
                path passes only through tables the caller sees.
            limit: The most tokens the excerpt may take.

        Returns:
            The tables the path passes through, each join's key
            pair, the tables no join reaches and the names that are
            no table the caller sees.
        """
        visible = {
            name.casefold(): name
            for name in self.harness.graph.tables
            if self.shown(name, view)
        }
        wanted = [
            visible[name.casefold()]
            for name in names
            if name.casefold() in visible
        ]
        unknown = [name for name in names if name.casefold() not in visible]
        route = self.harness.graph.route(wanted, set(visible.values()))
        found = []
        if len(route.tables) > 1:
            found.append("path: " + " -> ".join(route.tables))
        found += [f"- {left} = {right}" for left, right in route.keys]
        if route.missing:
            found.append("no join reaches: " + ", ".join(route.missing))
        if unknown:
            found.append("not found: " + ", ".join(unknown))
        return bound("joins", found, limit)

    # The method is named values, as the step is, so it comes last:
    # the annotations of any method after it would read it, not the
    # values module.
    def values(
        self, text: str, view: View = everyone, limit: int = LIMIT
    ) -> Excerpt:
        """Runs the values step: the columns that hold named values.

        Args:
            text: A question or a phrase that names values.
            view: Reports whether the caller may see a concept.
            limit: The most tokens the excerpt may take.

        Returns:
            A line for each run of the text's words that a visible
            table's column holds, with the column and where the
            value was read: the dictionary or the database.
        """
        found = [
            f"- {match.text!r} -> {match.column} ({match.origin})"
            for match in self.harness.lookup.find(text)
            if self.shown(match.column.rsplit(".", 1)[0], view)
        ]
        return bound("values", found, limit)

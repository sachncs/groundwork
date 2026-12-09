# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Harness: retrieval as a loop of steps, not a single lookup.

One question rarely names the concepts it needs. The harness reads
the question and runs retrieval's steps in turn, each adding what it
finds to a shared tally of weights over columns, tables and
concepts, then fills the token budget from that tally:

1. terms: the question's words, literals and numbers;
2. search: the concepts the words find, each lending the reciprocal
   of its rank to itself, to its tables and to the columns a
   definition's SQL names; and the columns whose names or
   dictionary words share the question's words;
3. values: the columns that hold a value the question names; its
   record counts the columns the lookup could not read;
4. expand: the concepts the best ones link to, at half their weight,
   round after round until a round adds nothing or the candidates
   already overfill the budget;
5. answer: the columns a question implies but does not name, such
   as the date that tells someone's age or the name to report, in
   the best tables, when the question's words cue them;
6. named: the columns of the best tables whose names share a word
   with the question;
7. joins: the shortest join path that connects the best tables, its
   tables and key columns weighed in;
8. fill: the notes that cover the most weight per token, from the
   concepts the steps reached and nothing else: a table no step
   reached is never shown, so the loop is held to what it found,
   as a ranked list is. Only the best of a set of alternatives is
   shown, and a table may be shown as a brief of its heaviest
   columns alone.

A gathering may be held to what a caller sees. The steps then still
weigh every concept, as a search scores its words over the whole
bundle, but only the concepts the caller's view admits are ranked
or filled: the budget is spent on what the caller may read, and a
hidden concept never shadows an alternative the caller sees. Where
what is hidden must not move even the order of what is shown, as
for a server's callers, narrowed readies the steps over the visible
concepts alone.

Every step is recorded: what it was handed, what it found, and the
tokens the candidates it leaves would take. No model takes part; the
same question always gathers the same notes. Each step is a method
over a Tally, so an outside agent can drive the same steps one at a
time, in its own order.

Typical use:

    harness = harness.Harness(concepts, assets, lookup)
    gathering = harness.gather("orders shipped to Lisbon", budget=1000)
    for note in gathering.notes:
        print(note.text)
"""

import dataclasses
import math
import re
from collections.abc import Callable, Iterable, Sequence

from groundwork.core import values
from groundwork.retrieval import budget as budgets
from groundwork.retrieval import graph
from groundwork.retrieval import lookup as lookups
from groundwork.retrieval import notes
from groundwork.retrieval import search
from groundwork.retrieval import terms

DEPTH = 50
SPREAD = 10
ROUNDS = 2
DISCOUNT = 0.5
FLOOR = 0.3
DESCRIBED = 0.5
VALUE = 1.0
TABLES = 3
NEAR = 0.5
BACKGROUND = 0.1
CUE = 0.5
NAMED = 1.0
TIGHT = 0.75
View = Callable[[values.Concept], bool]
YEAR = re.compile(r"^(1[89]|20)\d\d$")
DATE = "date"
NAME = "name"
CUES = {
    DATE: frozenset("""
        age old older oldest young younger youngest born birth birthday
        when date year month day recent latest earliest newest
        """.split()),
    NAME: frozenset("name called named title".split()),
}
SHAPES = {
    DATE: frozenset("date time year birth birthday dob day month".split()),
    NAME: frozenset("name title forename surname".split()),
}


@dataclasses.dataclass(frozen=True, slots=True)
class Step:
    """One step of the loop, as the record of a gathering keeps it.

    Attributes:
        name: The step: "terms", "search", "values", "expand",
            "answer", "named", "joins" or "fill".
        given: What it was handed, for people.
        found: What it found, for people, best first.
        spent: The whitespace tokens the notes would take after it:
            the smallest forms of every candidate, or for fill the
            notes taken.
    """

    name: str
    given: str
    found: tuple[str, ...]
    spent: int


@dataclasses.dataclass(frozen=True, slots=True)
class Gathering:
    """What the loop gathered for one question.

    Attributes:
        notes: The notes to show, in the order they were taken.
        ranked: Every candidate concept, best first.
        steps: Each step the loop ran, in order.
    """

    notes: tuple[notes.Note, ...]
    ranked: tuple[str, ...]
    steps: tuple[Step, ...]

    @property
    def spent(self) -> int:
        """The whitespace tokens the notes take."""
        return sum(note.size for note in self.notes)


class Tally:
    """The weights the steps have found so far, for one question.

    Attributes:
        weights: The weight of each column, table and concept.
        steps: The steps run so far, in order.
    """

    def __init__(self) -> None:
        """Starts with nothing weighed."""
        self.weights: dict[str, float] = {}
        self.steps: list[Step] = []

    def lift(self, name: str, weight: float) -> bool:
        """Raises one weight to at least a value.

        Args:
            name: A column, a table as "<table>.*", or a concept ID.
            weight: The value.

        Returns:
            True when the weight rose.
        """
        if weight <= self.weights.get(name, 0.0):
            return False
        self.weights[name] = weight
        return True

    def table(self, name: str) -> float:
        """Weighs a table by itself and its best column.

        Args:
            name: The table's name.

        Returns:
            The larger of the table's weight and its columns'.
        """
        prefix = f"{name}."
        return max(
            (
                weight
                for key, weight in self.weights.items()
                if key.startswith(prefix)
            ),
            default=0.0,
        )


class Harness:
    """Retrieval's own loop over one bundle and its source's tables.

    Attributes:
        search: The lexical search over the bundle's concepts.
        graph: The links among the concepts.
        scribe: Writes each concept in the forms it may be shown in.
        lookup: The values the source's columns hold.
        columns: Each column's words: its name's, then its
            description's, as "<table>.<column>".
        owners: Each surveyed column's table, by "<table>.<column>".
        rarity: Each word's inverse document frequency over the
            columns.
        reach: What each concept's largest form covers, and the
            size of its smallest form, by the concept's ID.
    """

    def __init__(
        self,
        concepts: Iterable[values.Concept],
        assets: Iterable[values.Asset],
        lookup: lookups.Lookup | None = None,
        engine: search.Search | None = None,
    ) -> None:
        """Readies the steps over one bundle.

        Args:
            concepts: Every concept in the bundle.
            assets: The source's tables and views, as a survey reads
                them.
            lookup: The value lookup; the data dictionary's listed
                values alone when None.
            engine: The search over the concepts, when one is built.
        """
        listed = list(concepts)
        tables = list(assets)
        self.search = engine or search.Search(listed)
        self.graph = graph.Graph(listed)
        self.scribe = notes.Scribe(tables)
        self.lookup = lookup or lookups.Lookup.listed(tables)
        self.columns: dict[str, tuple[set[str], set[str]]] = {}
        self.owners: dict[str, str] = {}
        for asset in tables:
            for column in asset.columns:
                self.owners[f"{asset.name}.{column.name}"] = asset.name
                self.columns[f"{asset.name}.{column.name}"] = (
                    set(terms.words(f"{asset.name} {column.name}")),
                    set(terms.words(column.description)),
                )
        counts: dict[str, int] = {}
        for name, described in self.columns.values():
            for word in name | described:
                counts[word] = counts.get(word, 0) + 1
        self.reach: dict[str, tuple[frozenset[str], int]] = {}
        for path, concept in self.search.concepts.items():
            forms = self.scribe.forms(concept)
            if forms:
                self.reach[path] = (forms[-1].covers, forms[0].size)
        size = len(self.columns)
        self.rarity = {
            word: math.log(1 + (size - count + 0.5) / (count + 0.5))
            for word, count in counts.items()
        }

    def narrowed(self, concepts: Iterable[values.Concept]) -> "Harness":
        """Readies the same steps over part of the bundle.

        The new harness knows nothing of what it is not handed: its
        search counts word rarity over the concepts handed alone, its
        links and joins are theirs, its columns and values are those
        of the tables they bind. A gathering over it is therefore the
        gathering the bundle would give if it held those concepts
        alone.

        Args:
            concepts: The concepts to keep.

        Returns:
            The harness over them.
        """
        kept = list(concepts)
        names = {
            concept.binding.name
            for concept in kept
            if concept.binding is not None
        }
        assets = [
            asset
            for name, asset in self.scribe.assets.items()
            if name in names
        ]
        lookup = self.lookup.only(lambda column: self.owner(column) in names)
        clock = self.search.clock
        return Harness(kept, assets, lookup, search.Search(kept, clock))

    def owner(self, column: str) -> str:
        """Names the table a qualified column belongs to.

        Args:
            column: A column, as "<table>.<column>".

        Returns:
            Its table, by the survey's columns when it is one of them;
            else as graph.owner reads it.
        """
        found = self.owners.get(column)
        return found or graph.owner(column, self.graph.tables)

    def gather(
        self, question: str, budget: int, view: View = search.everyone
    ) -> Gathering:
        """Runs the loop for one question within a token budget.

        Args:
            question: The question's words.
            budget: The most whitespace tokens the notes may take.
            view: Reports whether a concept may be ranked or shown;
                every concept by default.

        Returns:
            The notes and the ranked candidates, only those the view
            admits, and each step run. The steps before fill record
            what they weighed, whatever the view, so their record is
            not for a caller.
        """
        tally = Tally()
        read = terms.extract(question)
        tally.steps.append(
            Step(
                "terms",
                question,
                read.words + read.literals + read.numbers,
                0,
            )
        )
        self.find(question, read, tally)
        self.match(question, tally)
        for _ in range(ROUNDS):
            if not self.expand(tally) or self.spent(tally) >= budget:
                break
        self.answer(read, tally)
        self.named(read, tally)
        self.join(tally)
        return self.fill(tally, budget, view)

    def find(self, question: str, read: terms.Terms, tally: Tally) -> None:
        """Runs the search step: concepts and columns by their words.

        Args:
            question: The question's words.
            read: Its terms.
            tally: The weights so far; raised in place.
        """
        hits = self.search.find(question, limit=DEPTH)
        for place, hit in enumerate(hits):
            share = 1.0 / (place + 1)
            tally.lift(hit.path, share)
            bound = self.search.concepts[hit.path].binding is not None
            for name in self.covers(hit.path):
                if not bound or name.endswith(f".{notes.EVERY}"):
                    tally.lift(name, share)
        scores = {
            column: self.relevance(column, read.words)
            for column in self.columns
        }
        top = max(scores.values(), default=0.0)
        matched = []
        for column, score in scores.items():
            if top and score / top >= FLOOR:
                tally.lift(column, score / top)
                matched.append(column)
        matched.sort(key=lambda column: -scores[column])
        found = [hit.path for hit in hits[:SPREAD]] + matched[:SPREAD]
        tally.steps.append(
            Step(
                "search",
                " ".join(read.words),
                tuple(found),
                self.spent(tally),
            )
        )

    def relevance(self, column: str, words: Sequence[str]) -> float:
        """Scores how well a column's words meet the question's.

        Args:
            column: The column, as "<table>.<column>".
            words: The question's words.

        Returns:
            The summed rarity of each question word in the column's
            or its table's name, and DESCRIBED times it for a word
            only in its description.
        """
        name, described = self.columns[column]
        score = 0.0
        for word in words:
            if word in name:
                score += self.rarity.get(word, 0.0)
            elif word in described:
                score += DESCRIBED * self.rarity.get(word, 0.0)
        return score

    def covers(self, path: str) -> frozenset[str]:
        """Lists what a concept covers in its largest form.

        Args:
            path: The concept's ID.

        Returns:
            Its columns and tables; nothing for an unknown concept.
        """
        return self.reach.get(path, (frozenset(), 0))[0]

    def match(self, question: str, tally: Tally) -> None:
        """Runs the values step: the columns that hold named values.

        A value several columns hold is shared among them.

        Args:
            question: The question's words.
            tally: The weights so far; raised in place.
        """
        found = self.lookup.find(question)
        holders: dict[str, int] = {}
        for match in found:
            holders[match.text] = holders.get(match.text, 0) + 1
        for match in found:
            weight = max(VALUE / holders[match.text], FLOOR)
            table = self.owner(match.column)
            tally.lift(match.column, weight)
            tally.lift(f"{table}.{notes.EVERY}", weight)
        unread = len(self.lookup.skipped)
        given = f"{question} [{unread} columns unread]" if unread else question
        tally.steps.append(
            Step(
                "values",
                given,
                tuple(f"{match.text} -> {match.column}" for match in found),
                self.spent(tally),
            )
        )

    def expand(self, tally: Tally) -> bool:
        """Runs one round of the expand step from the best concepts.

        Args:
            tally: The weights so far; raised in place.

        Returns:
            True when the round weighed anything new.
        """
        best = self.ranked(tally)[:SPREAD]
        found = []
        for path in best:
            lent = tally.weights.get(path, 0.0) * DISCOUNT
            for other in self.graph.expand(path):
                if tally.lift(other, lent):
                    found.append(other)
                    for name in self.covers(other):
                        if name.endswith(f".{notes.EVERY}"):
                            tally.lift(name, lent)
        tally.steps.append(
            Step("expand", ", ".join(best), tuple(found), self.spent(tally))
        )
        return bool(found)

    def answer(self, read: terms.Terms, tally: Tally) -> None:
        """Runs the answer step: the columns a question implies.

        A question asks for a kind of answer without naming the
        column that holds it: how old someone is, or when something
        happened, is read from a date; who or what is reported by a
        name. When the question's words, or a year it states, cue
        such a kind, the columns of that kind in the TABLES best
        tables are weighed at CUE times their table's weight: those
        whose name says so, or, for a date, whose type does.

        Args:
            read: The question's terms.
            tally: The weights so far; raised in place.
        """
        asked = set(read.words)
        if any(YEAR.match(number) for number in read.numbers):
            asked.add("year")
        kinds = [kind for kind, cues in CUES.items() if asked & cues]
        weights = {table: tally.table(table) for table in self.scribe.assets}
        best = sorted(
            (table for table in weights if weights[table] > 0),
            key=lambda table: (-weights[table], table),
        )[:TABLES]
        found = []
        for table in best:
            for column in self.scribe.assets[table].columns:
                said = set(terms.words(column.name))
                typed = column.kind.lower()
                if any(
                    said & SHAPES[kind] or (kind == DATE and DATE in typed)
                    for kind in kinds
                ):
                    name = f"{table}.{column.name}"
                    if tally.lift(name, CUE * weights[table]):
                        found.append(name)
        tally.steps.append(
            Step("answer", ", ".join(kinds), tuple(found), self.spent(tally))
        )

    def named(self, read: terms.Terms, tally: Tally) -> None:
        """Runs the named step: the columns the question names.

        A column whose name shares a word with the question, in one
        of the TABLES best tables, is weighed at NAMED times its
        table's weight, so a column the question names is kept even
        when its words are common among the table's columns, which
        search alone would weigh too lightly.

        Args:
            read: The question's terms.
            tally: The weights so far; raised in place.
        """
        asked = set(read.words)
        weights = {table: tally.table(table) for table in self.scribe.assets}
        best = sorted(
            (table for table in weights if weights[table] > 0),
            key=lambda table: (-weights[table], table),
        )[:TABLES]
        found = []
        for table in best:
            for column in self.scribe.assets[table].columns:
                if asked & set(terms.words(column.name)):
                    name = f"{table}.{column.name}"
                    if tally.lift(name, NAMED * weights[table]):
                        found.append(name)
        tally.steps.append(Step("named", "", tuple(found), self.spent(tally)))

    def join(self, tally: Tally) -> None:
        """Runs the joins step over the best tables.

        The tables within NEAR of the best table's weight, at most
        TABLES of them, are connected by the shortest join path;
        the tables it passes through and its key columns are weighed
        at the least weight among those tables.

        Args:
            tally: The weights so far; raised in place.
        """
        weights = {table: tally.table(table) for table in self.graph.tables}
        ordered = sorted(
            (table for table in weights if weights[table] > 0),
            key=lambda table: (-weights[table], table),
        )
        top = weights[ordered[0]] if ordered else 0.0
        chosen = [table for table in ordered if weights[table] >= NEAR * top][
            :TABLES
        ]
        route = self.graph.route(chosen)
        least = min((weights[table] for table in chosen), default=0.0)
        for table in route.tables:
            tally.lift(f"{table}.{notes.EVERY}", least)
            tally.lift(self.graph.tables[table], least * DISCOUNT)
        for left, right in route.keys:
            tally.lift(left, least)
            tally.lift(right, least)
        tally.steps.append(
            Step(
                "joins",
                ", ".join(chosen),
                tuple(f"{left} = {right}" for left, right in route.keys),
                self.spent(tally),
            )
        )

    def ranked(self, tally: Tally) -> list[str]:
        """Ranks the candidate concepts by what they weigh.

        Args:
            tally: The weights so far.

        Returns:
            Each concept with any weight, or any weighed table or
            column, best first: its own weight plus the weight of
            what its largest form covers, summed exactly so the
            order a set yields them in never moves a score; ties by
            ID.
        """
        weights = tally.weights
        scores = {}
        for path in self.search.concepts:
            covered = self.covers(path)
            score = math.fsum(
                [weights.get(path, 0.0)]
                + [weights.get(name, 0.0) for name in covered]
            )
            if score > 0:
                scores[path] = score
        return sorted(scores, key=lambda path: (-scores[path], path))

    def candidates(
        self, tally: Tally, view: View = search.everyone
    ) -> list[notes.Note]:
        """Writes every candidate concept in each of its forms.

        Only the best of a set of alternatives is a candidate (see
        graph.leaders). A table may be shown as a brief of its
        weighed columns, and also as a brief of only those within
        TIGHT of its heaviest column's weight, so a table whose
        weighed columns are many still has a form that fits.

        Args:
            tally: The weights so far.
            view: Reports whether a concept may be a candidate; one
                it hides is dropped before the alternatives are
                settled.

        Returns:
            The forms of each ranked concept, the best first.
        """
        focus = {
            name
            for name, weight in tally.weights.items()
            if weight > 0 and not name.endswith(f".{notes.EVERY}")
        }
        ranked = graph.leaders(
            concept
            for concept in (
                self.search.concepts[path] for path in self.ranked(tally)
            )
            if view(concept)
        )
        heaviest: dict[str, float] = {}
        for name in focus:
            table = self.owner(name)
            heaviest[table] = max(
                heaviest.get(table, 0.0), tally.weights[name]
            )
        tight = {
            name
            for name in focus
            if tally.weights[name] >= TIGHT * heaviest[self.owner(name)]
        }
        found: list[notes.Note] = []
        for concept in ranked[:DEPTH]:
            forms = self.scribe.forms(concept, focus)
            if tight != focus:
                texts = {note.text for note in forms}
                forms += tuple(
                    note
                    for note in self.scribe.forms(concept, tight)
                    if note.text not in texts
                )
            found += forms
        return found

    def spent(self, tally: Tally) -> int:
        """Counts the tokens the candidates would take at the least.

        Args:
            tally: The weights so far.

        Returns:
            The sum, over every candidate, of its smallest form
            without a focus.
        """
        return sum(
            self.reach.get(path, (frozenset(), 0))[1]
            for path in self.ranked(tally)[:DEPTH]
        )

    def fill(
        self, tally: Tally, budget: int, view: View = search.everyone
    ) -> Gathering:
        """Runs the fill step and closes the record of the steps.

        Args:
            tally: The weights the steps found.
            budget: The most whitespace tokens the notes may take.
            view: Reports whether a concept may be ranked or shown.

        Returns:
            The gathering.
        """
        weights = dict(tally.weights)
        for column in self.columns:
            table = self.owner(column)
            share = BACKGROUND * tally.weights.get(f"{table}.{notes.EVERY}", 0)
            weights[column] = max(weights.get(column, 0.0), share)
        taken = budgets.fill(self.candidates(tally, view), weights, budget)
        tally.steps.append(
            Step(
                "fill",
                str(budget),
                tuple(note.path for note in taken),
                sum(note.size for note in taken),
            )
        )
        return Gathering(
            notes=tuple(taken),
            ranked=tuple(
                path
                for path in self.ranked(tally)
                if view(self.search.concepts[path])
            ),
            steps=tuple(tally.steps),
        )

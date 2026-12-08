# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Mining: definitions found in past queries, with no model.

A company's past queries already hold its definitions: each time
someone asked for "active customers" and wrote "status = 1", the
history recorded both the words and the SQL. mine lifts the units
out of every past query, groups the identical ones, and names each
group by the phrases of the questions and evidence that used it.

A phrase is a run of one to three words that neither starts nor
ends with a common word. Each past query lends weight to the phrases
it holds: a clause of its evidence that mentions one of the unit's
columns or literals weighs most, on the side that names the term
("active customers" in "active customers refers to status = 1");
the question weighs less; evidence about other units weighs least.
A phrase that many groups share says little about any of them, so
the weights are scaled by how rare each phrase is across groups,
and a longer phrase is preferred to a shorter one it contains.

One past query is one person's choice, and a definition mined from
it alone is as likely noise as knowledge. admit lets a finding stand
as a definition only when at least two distinct past queries use it,
or when the data dictionary confirms it: the description of a column
it reads names a word of a term evidence defines it as, one that the
column's and table's own names do not. A value code of one column,
such as "status = 1", is never admitted: a filter value belongs to
its column, not to a concept of its own, so it helps any question
that touches the column. A finding not admitted is held back, not
thrown away.

read takes the past questions from a file of JSON objects, one per
line, with the keys question, sql and evidence. A line whose split
is anything but "history" is held out and never read, and a line
about another database is skipped.

Typical use:

    >>> from groundwork.build import mining
    >>> entries = [
    ...     mining.Entry("How many active customers are there?",
    ...                  "SELECT COUNT(*) FROM customers WHERE status = 1",
    ...                  "active customers refers to status = 1"),
    ...     mining.Entry("List the names of active customers.",
    ...                  "SELECT name FROM customers WHERE status = 1"),
    ... ]
    >>> (found,) = mining.mine(
    ...     entries, {"customers": ["id", "name", "status"]}, "sqlite")
    >>> found.unit.text, found.uses, found.phrases[0]
    ('customers.status = 1', 2, 'active customers')
"""

import collections
import dataclasses
import json
import math
import pathlib
import re
from collections.abc import Collection, Iterable, Mapping, Sequence

from groundwork.build import discovery
from groundwork.build import units
from groundwork.core import errors
from groundwork.core import lineage

HISTORY = "history"
SUPPORT = 2
LONGEST = 3
PHRASES = 9
ANCHORED = 4.0
ASKED = 1.0
FOCUSED = 2.0
DEFINING = 0.5
STRAY = 0.25
LONGER = 0.25
WORD = re.compile(r"[a-z][a-z0-9]*")
CLAUSES = re.compile(r";|\n|\.\s")
MEANS = re.compile(
    r"\s+(?:refers?\s+to|means?|stands?\s+for|is\s+defined\s+as"
    r"|denotes|indicates)\s+|\s*=\s*",
    re.IGNORECASE,
)
# The words a clause of evidence must hold to define a unit of each
# kind, besides naming its columns or literals. A path is never
# defined in words.
SIGNS = {
    "subset": re.compile(r"^[^/*+]*$"),
    "ratio": re.compile(r"/|divid|ratio|percent|rate|share", re.IGNORECASE),
    "arithmetic": re.compile(r"[*+-]|sum of|times|minus|plus", re.IGNORECASE),
    "bucket": re.compile(r"[<>]|when|between|case", re.IGNORECASE),
    "aggregate": re.compile(
        r"sum|count|average|avg|total|max|min", re.IGNORECASE
    ),
}
STOP = frozenset("""
    a about above after all also among an and any are as at be been
    before being below between both but by can could did do does
    each either every for from give had has have how if in into is it
    its list many may me more most much my nor not of on only or other
    our out over per please provide show so some such tell than that
    the their them then there these they this those through to under
    up us was we were what when where which while who whom whose why
    will with within without would you your refer refers referring
    mean means stand stands denote denotes indicate indicates define
    defined calculate find identify state return mention mentioned
    """.split())


@dataclasses.dataclass(frozen=True, slots=True)
class Entry:
    """One past question, with the SQL that answered it.

    Attributes:
        question: The question as it was asked, possibly empty.
        sql: The statement that answered it.
        evidence: Documented knowledge the answer relied on, such as
            "active refers to status = 1", possibly empty.
    """

    question: str
    sql: str
    evidence: str = ""


def text(record: Mapping[str, object], key: str) -> str:
    """Reads one text field of a history line.

    Args:
        record: The parsed line.
        key: The field's name.

    Returns:
        The field, or "" when it is missing or not text.
    """
    value = record.get(key)
    return value if isinstance(value, str) else ""


def read(path: pathlib.Path, database: str | None = None) -> tuple[Entry, ...]:
    """Reads past questions from a file of JSON lines.

    Args:
        path: The file; each line an object with sql, and optionally
            question, evidence, database and split.
        database: The database whose lines to keep, or None for
            every line. A line without a database is kept.

    Returns:
        The entries, in file order. Lines whose split is not
        "history" are held out and left unread.

    Raises:
        groundwork.core.errors.Invalid: The file cannot be read, or
            a line is not a JSON object with sql text.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as failure:
        raise errors.Invalid(f"{path}: {failure}") from failure
    found = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as failure:
            raise errors.Invalid(f"{path}:{number}: {failure.msg}") from None
        if not isinstance(record, dict) or not text(record, "sql"):
            raise errors.Invalid(f"{path}:{number}: no sql")
        if record.get("split", HISTORY) != HISTORY:
            continue
        if database is not None and record.get("database", database) != (
            database
        ):
            continue
        found.append(
            Entry(
                text(record, "question"),
                text(record, "sql"),
                text(record, "evidence"),
            )
        )
    return tuple(found)


def grams(words: str) -> set[str]:
    """Lists the phrases a text holds.

    Args:
        words: Any text.

    Returns:
        Every run of one to three words that neither starts nor ends
        with a common word or a single letter; numbers are not words.
    """
    found = WORD.findall(words.lower())
    phrases = set()
    for size in range(1, LONGEST + 1):
        for start in range(len(found) - size + 1):
            run = found[start : start + size]
            if any(
                len(edge) < 2 or edge in STOP for edge in (run[0], run[-1])
            ):
                continue
            phrases.add(" ".join(run))
    return phrases


def anchored(clause: str, unit: units.Unit) -> bool:
    """Reports whether a clause of evidence speaks about a unit.

    Args:
        clause: One clause of evidence.
        unit: The unit.

    Returns:
        True when the clause names one of the unit's columns or
        holds one of its literals, as a whole word; for a value the
        unit derives, naming one of its tables is enough.
    """
    lowered = clause.lower()
    names = [column.rsplit(".", 1)[-1] for column in unit.columns]
    if unit.kind != "subset":
        names += [table.rsplit(".", 1)[-1] for table in unit.tables]
    for name in (*names, *unit.literals):
        pattern = rf"(?<![a-z0-9_]){re.escape(name.lower())}(?![a-z0-9_])"
        if name and re.search(pattern, lowered):
            return True
    return False


def vocabulary(unit: units.Unit) -> tuple[set[str], set[str]]:
    """Lists the words that tie a phrase to a unit.

    Args:
        unit: The unit.

    Returns:
        The words of its table and column names, and those together
        with the words of its literals.
    """
    names = set()
    for name in (*unit.tables, *unit.columns):
        names.update(WORD.findall(name.lower()))
    spoken = set(names)
    for literal in unit.literals:
        spoken.update(WORD.findall(literal.lower()))
    return names, spoken - STOP


def weigh(entry: Entry, unit: units.Unit) -> dict[str, float]:
    """Weighs the phrases one past query lends a unit it used.

    Evidence that speaks about the unit lends the most. In the
    question, a phrase holding a word of the unit's names or
    literals lends more, unless it holds only names; a phrase
    holding a word that evidence gives to another unit lends least.

    Args:
        entry: The past query.
        unit: A unit its SQL holds.

    Returns:
        Each phrase with its weight: the most of the weights of the
        places it appears in.
    """
    weights: dict[str, float] = {}

    def lift(words: str, weight: float) -> None:
        """Raises the weight of every phrase a text holds.

        Args:
            words: The text.
            weight: The weight of the place it appears in.
        """
        for found in grams(words):
            weights[found] = max(weights.get(found, 0.0), weight)

    names, spoken = vocabulary(unit)
    owned: set[str] = set()
    elsewhere: set[str] = set()
    for clause in CLAUSES.split(entry.evidence):
        sides = MEANS.split(clause, maxsplit=1)
        if not anchored(sides[-1], unit):
            lift(clause, STRAY)
            elsewhere.update(WORD.findall(sides[0].lower()))
        elif len(sides) == 2:
            lift(sides[0], ANCHORED)
            lift(sides[1], DEFINING)
            owned.update(WORD.findall(sides[0].lower()))
        else:
            lift(clause, ANCHORED - ASKED)
    elsewhere -= owned | spoken | STOP
    for found in grams(entry.question):
        words = set(found.split())
        weight = ASKED
        if words & elsewhere:
            weight = STRAY
        elif words & spoken and not words <= names:
            weight = FOCUSED
        weights[found] = max(weights.get(found, 0.0), weight)
    return weights


def term(words: str) -> str:
    """Reads the term one side of a clause of evidence names.

    Args:
        words: The side that names the term, such as "the active
            customers" in "the active customers refers to ...".

    Returns:
        Its words without the common words at either end, or ""
        when none is left or more than three are.
    """
    found = WORD.findall(words.lower())
    while found and (found[0] in STOP or len(found[0]) < 2):
        found.pop(0)
    while found and (found[-1] in STOP or len(found[-1]) < 2):
        found.pop()
    return " ".join(found) if len(found) <= LONGEST else ""


def terms(entry: Entry, unit: units.Unit) -> set[str]:
    """Finds the terms a past query's evidence defines as a unit.

    Args:
        entry: The past query.
        unit: A unit its SQL holds.

    Returns:
        The term of each clause that says what a term means in words
        that name the unit's columns or literals and fit its kind:
        an operation for a derived value, none for a subset.
    """
    sign = SIGNS.get(unit.kind)
    found = set()
    for clause in CLAUSES.split(entry.evidence):
        sides = MEANS.split(clause, maxsplit=1)
        if (
            len(sides) == 2
            and sign is not None
            and sign.search(sides[1])
            and anchored(sides[1], unit)
        ):
            named = term(sides[0])
            if named:
                found.add(named)
    return found


def rank(
    scores: Sequence[Mapping[str, float]], named: Sequence[Collection[str]]
) -> list[tuple[str, ...]]:
    """Orders each group's phrases by how well they name it.

    A phrase's weight is scaled by how rare it is across groups and
    raised a little for each word past the first.

    Args:
        scores: The summed phrase weights of each group.
        named: The terms evidence defines as each group's unit.

    Returns:
        Each group's best phrases, at most nine: its terms first,
        then the others, each best first. A phrase inside a better
        one already chosen comes after all the rest.
    """
    spread: collections.Counter[str] = collections.Counter()
    for score in scores:
        spread.update(score.keys())
    ranked = []
    for score, defined in zip(scores, named):
        final = {
            found: weight
            * math.log(1 + len(scores) / spread[found])
            * (1 + LONGER * found.count(" "))
            for found, weight in score.items()
        }
        ordered = [
            found
            for _, found in sorted(
                (-weight, found) for found, weight in final.items()
            )
        ]
        chosen = [found for found in ordered if found in defined]
        inside = []
        for found in ordered:
            if found in chosen:
                continue
            if any(f" {found} " in f" {better} " for better in chosen):
                inside.append(found)
            else:
                chosen.append(found)
        ranked.append(tuple([*chosen, *inside][:PHRASES]))
    return ranked


def distinguish(
    found: Sequence[discovery.Finding],
) -> list[discovery.Finding]:
    """Keeps two findings from sharing a title by accident.

    Findings are taken the best supported first. One whose best
    phrase an earlier finding already holds as its title takes its
    next free phrase instead, or its unit's label when none is free,
    unless the phrase is one of its terms: a term two units share
    makes them alternatives, never a renaming.

    Args:
        found: The findings, each with its phrases ranked.

    Returns:
        The findings in the same order, their phrases reordered so
        the first is the title.
    """
    titles: set[str] = set()
    settled = list(found)
    for position in sorted(
        range(len(found)),
        key=lambda at: (
            -found[at].support,
            -found[at].uses,
            found[at].unit.kind,
            found[at].unit.sql,
        ),
    ):
        finding = found[position]
        pick = next(
            (
                phrase
                for phrase in finding.phrases
                if phrase in finding.terms or phrase not in titles
            ),
            discovery.label(finding.unit),
        )
        titles.add(pick)
        settled[position] = dataclasses.replace(
            finding,
            phrases=(
                pick,
                *(phrase for phrase in finding.phrases if phrase != pick),
            ),
        )
    return settled


def distinct(used: Iterable[Entry]) -> int:
    """Counts the distinct queries among past queries.

    Args:
        used: The past queries.

    Returns:
        How many distinct statements they hold, ignoring case and
        spacing, so a query asked twice counts once.
    """
    return len({" ".join(entry.sql.casefold().split()) for entry in used})


def mine(
    entries: Iterable[Entry],
    catalog: Mapping[str, Iterable[str]],
    dialect: str = lineage.DIALECT,
    keys: Collection[str] = (),
    hidden: Collection[str] = (),
) -> tuple[discovery.Finding, ...]:
    """Finds the definitions past queries share.

    Args:
        entries: The past questions with their SQL.
        catalog: The column names of each table, by its name.
        dialect: The SQL dialect the SQL is written in.
        keys: The qualified key columns of the catalog's tables.
        hidden: Qualified columns no definition may read, such as
            sensitive ones and every column of a restricted table.

    Returns:
        One finding per distinct unit, in the order first seen, with
        its phrases, terms, uses, support and questions. SQL that
        does not trace against the catalog is skipped.
    """
    groups: dict[tuple[str, str], tuple[units.Unit, list[Entry]]] = {}
    for entry in entries:
        try:
            found = units.extract(entry.sql, catalog, dialect, keys)
        except errors.Invalid:
            continue
        for unit in found:
            if not set(unit.columns) & set(hidden):
                key = (unit.kind, unit.sql)
                groups.setdefault(key, (unit, []))[1].append(entry)
    scores = []
    named = []
    for unit, used in groups.values():
        score: collections.Counter[str] = collections.Counter()
        defined: set[str] = set()
        for entry in used:
            score.update(weigh(entry, unit))
            defined |= terms(entry, unit)
        scores.append(score)
        named.append(defined)
    return tuple(
        distinguish(
            [
                discovery.Finding(
                    unit=unit,
                    phrases=(
                        (discovery.label(unit), *phrases)
                        if unit.kind == "path"
                        else phrases
                    ),
                    terms=tuple(sorted(defined)),
                    uses=len(used),
                    support=distinct(used),
                    questions=tuple(
                        dict.fromkeys(
                            entry.question for entry in used if entry.question
                        )
                    ),
                    origin=discovery.HISTORY,
                )
                for (unit, used), phrases, defined in zip(
                    groups.values(), rank(scores, named), named
                )
            ]
        )
    )


def stem(word: str) -> str:
    """Drops a plural ending, so "customers" matches "customer".

    Args:
        word: A lowercase word.

    Returns:
        For a word longer than three letters, "ies" written "y", or
        else a trailing "s" dropped unless it ends in "ss"; any other
        word as it is.
    """
    if len(word) <= 3 or word.endswith("ss"):
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    return word.removesuffix("s")


def confirmed(
    finding: discovery.Finding, described: Mapping[str, str]
) -> bool:
    """Reports whether the data dictionary names what a finding defines.

    Args:
        finding: The finding.
        described: The description of each qualified column, its
            documented values included.

    Returns:
        True when a word of a term evidence defines it as, other
        than a common word or a word of its tables' and columns'
        names, is a word of the description of a column it reads.
        Words are compared without their plural endings.
    """
    names, _ = vocabulary(finding.unit)
    spoken = {
        word for name in finding.terms for word in WORD.findall(name.lower())
    }
    wanted = {stem(word) for word in spoken - STOP} - {
        stem(word) for word in names
    }
    told = {
        stem(word)
        for column in finding.unit.columns
        for word in WORD.findall(described.get(column, "").lower())
    }
    return bool(wanted & told)


def coded(unit: units.Unit) -> bool:
    """Reports whether a unit is a value code of one column.

    Args:
        unit: The unit.

    Returns:
        True for a subset whose condition reads a single column, such
        as "status = 1" or "weight IS NULL OR weight = 0".
    """
    return unit.kind == "subset" and len(unit.columns) == 1


def admit(
    found: Iterable[discovery.Finding], described: Mapping[str, str]
) -> tuple[tuple[discovery.Finding, ...], tuple[discovery.Finding, ...]]:
    """Separates the findings that stand as definitions from the rest.

    Args:
        found: The findings mined from past queries.
        described: The description of each qualified column, its
            documented values included.

    Returns:
        The findings admitted, those at least two distinct past
        queries support or the dictionary confirms, then those held
        back, each in the order given. A value code of one column is
        always held back: it belongs to its column.
    """
    admitted = []
    held = []
    for finding in found:
        if coded(finding.unit):
            held.append(finding)
        elif finding.support >= SUPPORT or confirmed(finding, described):
            admitted.append(finding)
        else:
            held.append(finding)
    return tuple(admitted), tuple(held)

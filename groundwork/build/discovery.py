# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Discovery: definitions found without a model, drafted as concepts.

Mining past queries and reading a data dictionary both end in the
same place: units, each with the phrases people use for it. A
Finding holds one unit, its phrases and where it came from; draft
turns findings into DRAFT definition concepts under definitions/
and the source's name, which retrieval indexes like any other
concept. The best phrase is
the title and the next ones the tags, so a question in the same
words finds the definition.

A phrase that names two different units is never settled by
picking one. Both are drafted, each lists the other under the
x-groundwork-alternatives extension, and each body links to the
other, so a reader and retrieval's link walk always see both until
a person decides. Alternatives are listed the best supported first,
and a unit that does not stand as a definition is still listed,
unlinked, under each definition that shares its words.

Each definition's SQL is its computation, and the lineage traced
from it is recorded as for any definition. A unit whose SQL does not
trace against the catalog is not drafted.

A value a past query filtered on belongs to its column more than to
a concept of its own. annotate lists, in a table's concept, the
units past queries took over the table's columns, the best supported
first, and tags the concept with the words for them; so a question
that touches the column finds the table and its values, whether or
not the unit stands as a definition.

Typical use:

    >>> import datetime
    >>> from groundwork.build import discovery, units
    >>> from groundwork.core import values
    >>> unit = units.extract(
    ...     "SELECT id FROM orders WHERE status = 'done'",
    ...     {"orders": ["id", "status"]}, "sqlite")[0]
    >>> found = discovery.Finding(unit, ("done orders", "finished"),
    ...                           uses=3)
    >>> event = values.Event(
    ...     "groundwork/discovery",
    ...     datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc))
    >>> (concept,) = discovery.draft(
    ...     [found], "shop", "sqlite", {"orders": ["id", "status"]}, event)
    >>> concept.path, concept.title, concept.tags
    ('definitions/shop/done-orders', 'Done orders', ('finished',))
"""

import collections
import dataclasses
import re
from collections.abc import Iterable, Mapping, MutableMapping, Sequence

from groundwork.build import units
from groundwork.bundle import definition
from groundwork.bundle import links
from groundwork.core import errors
from groundwork.core import values

FOLDER = "definitions"
KIND = "Attested Computation"
EXTENSION = "x-groundwork-discovery"
ALTERNATIVES = "x-groundwork-alternatives"
HISTORY = "history"
DICTIONARY = "dictionary"
QUESTIONS = 5
TAGS = 8
USES = 6
LENGTH = 60
UNSAFE = re.compile(r"[^a-z0-9]+")
NOUNS = {
    "subset": "The {tables} rows where {text}.",
    "path": "How {tables} join: {text}.",
    "ratio": "The ratio {text}, over {tables}.",
    "bucket": "The bucketing {text}, over {tables}.",
    "arithmetic": "The value {text}, over {tables}.",
    "aggregate": "The aggregate {text}, over {tables}.",
}


@dataclasses.dataclass(frozen=True, slots=True)
class Finding:
    """One unit found without a model, with the words for it.

    Attributes:
        unit: The unit.
        phrases: The phrases people use for it, best first; the
            first is its title and the next are its tags.
        terms: The phrases documented knowledge defines as it, such
            as "active customers" where evidence says "active
            customers refers to status = 1"; a term two units share
            makes them alternatives.
        uses: How many past queries used it; 0 when it was not
            found in query history.
        support: How many distinct past queries used it, a query
            asked twice counted once; 0 when it was not found in
            query history.
        questions: The past questions that used it, in order.
        origin: "history" or "dictionary".
        note: A sentence for people on what backs the finding,
            such as what a profile of the data showed.
    """

    unit: units.Unit
    phrases: tuple[str, ...] = ()
    terms: tuple[str, ...] = ()
    uses: int = 0
    questions: tuple[str, ...] = ()
    origin: str = HISTORY
    note: str = ""
    support: int = 0


def label(unit: units.Unit) -> str:
    """Names a unit by its structure, when no words name it.

    Args:
        unit: The unit.

    Returns:
        For a path, the last part of each table's name joined by
        "and"; otherwise the names of the columns it reads followed
        by its kind.
    """
    if unit.kind == "path":
        tables = [
            " ".join(UNSAFE.split(table.rsplit(".", 1)[-1].lower())).strip()
            for table in unit.tables
        ]
        return " and ".join(tables)
    words = [
        word
        for column in unit.columns
        for word in UNSAFE.split(column.rsplit(".", 1)[-1].lower())
        if word
    ]
    return " ".join(dict.fromkeys([*words, unit.kind]))


def phrase(finding: Finding) -> str:
    """Names a finding by its best phrase.

    Args:
        finding: The finding.

    Returns:
        Its first phrase, or its unit's label when it has none.
    """
    return finding.phrases[0] if finding.phrases else label(finding.unit)


def slug(text: str) -> str:
    """Writes a phrase as the last part of a concept ID.

    Args:
        text: The phrase.

    Returns:
        Its lowercase letters and digits joined by hyphens, at most
        sixty characters; "definition" when nothing is left.
    """
    written = UNSAFE.sub("-", text.lower()).strip("-")
    return written[:LENGTH].strip("-") or "definition"


def describe(unit: units.Unit) -> str:
    """Says in one sentence what a unit defines.

    Args:
        unit: The unit.

    Returns:
        The sentence, naming its tables and its defining part.
    """
    return NOUNS[unit.kind].format(
        tables=", ".join(unit.tables), text=unit.text
    )


def provenance(finding: Finding) -> str:
    """Says where a finding came from, for the concept body.

    Args:
        finding: The finding.

    Returns:
        A paragraph citing how many past queries used it and how
        many of them are distinct, or that it was proposed from the
        data dictionary, with its note.
    """
    if finding.origin == HISTORY:
        plural = "query" if finding.uses == 1 else "queries"
        said = f"Used by {finding.uses} past {plural} in query history"
        if finding.support != finding.uses:
            said += f", {finding.support} of them distinct"
        said += "."
    else:
        said = "Proposed from the data dictionary, with no query history."
    if finding.note:
        said = f"{said} {finding.note}"
    return f"{said} It has no attester until a person certifies it."


def place(findings: Sequence[Finding], source: str) -> list[str]:
    """Chooses a distinct concept ID for each finding.

    Args:
        findings: The findings, in the order IDs are handed out.
        source: The configured name of the source they are about.

    Returns:
        One concept ID per finding: definitions/, the source's name
        and its phrase, numbered from 2 when an earlier finding took
        the phrase.
    """
    taken: set[str] = set()
    placed = []
    for finding in findings:
        stem = f"{FOLDER}/{source}/{slug(phrase(finding))}"
        path, number = stem, 1
        while path in taken:
            number += 1
            path = f"{stem}-{number}"
        taken.add(path)
        placed.append(path)
    return placed


def mention(finding: Finding, path: str, shared: Sequence[str]) -> str:
    """Writes one alternative as a bullet of a definition's body.

    Args:
        finding: The alternative.
        path: Its concept ID, or "" when it is not drafted.
        shared: The phrases it shares with the definition.

    Returns:
        Its title, linked when it is drafted; the phrases shared;
        what it defines; and how many distinct past queries support
        it, when it was found in query history, saying so when it is
        not drafted.
    """
    name = entitle(finding)
    if path:
        name = f"[{name}](/{path}.md)"
    named = ", ".join(f'"{word}"' for word in shared)
    line = f"- {name}, also named {named}: {describe(finding.unit)}"
    if finding.origin == HISTORY:
        plural = "query" if finding.support == 1 else "queries"
        line += f" Used by {finding.support} distinct past {plural}"
        line += "." if path else ", not a definition of its own."
    return line


def body(finding: Finding, title: str, others: Sequence[str]) -> str:
    """Writes the Markdown body of a definition.

    Args:
        finding: The finding.
        title: The concept's title.
        others: Each alternative, as mention writes it, the best
            supported first.

    Returns:
        The heading, description, provenance and SQL; the questions
        that used it; and a linked section of its alternatives.
    """
    parts = [
        f"# {title}",
        describe(finding.unit),
        provenance(finding),
        f"```sql\n{finding.unit.sql}\n```",
    ]
    if finding.questions:
        asked = "\n".join(
            f"- {question}" for question in finding.questions[:QUESTIONS]
        )
        parts += ["# Questions", asked]
    if others:
        parts += [
            "# Alternatives",
            "The same words name other definitions. None is chosen over"
            " another until a person reviews them.",
            "\n".join(others),
        ]
    return "\n\n".join(parts) + "\n"


def entitle(finding: Finding) -> str:
    """Writes a finding's phrase as a title.

    Args:
        finding: The finding.

    Returns:
        The phrase with its first letter capitalized.
    """
    text = phrase(finding)
    return text[:1].upper() + text[1:]


def record(finding: Finding) -> dict[str, object]:
    """Writes the x-groundwork-discovery extension of a finding.

    Args:
        finding: The finding.

    Returns:
        Its kind, origin, uses, support and phrase, and its terms
        and note when it has them, as YAML-native values.
    """
    written: dict[str, object] = {
        "kind": finding.unit.kind,
        "origin": finding.origin,
        "uses": finding.uses,
        "support": finding.support,
        "phrase": phrase(finding),
    }
    if finding.terms:
        written["terms"] = list(finding.terms)
    if finding.note:
        written["note"] = finding.note
    return written


def trace(
    findings: Iterable[Finding],
    source: str,
    dialect: str,
    catalog: Mapping[str, Iterable[str]],
    memo: MutableMapping[str, Mapping[str, object] | None] | None = None,
) -> list[tuple[Finding, Mapping[str, object]]]:
    """Keeps each distinct unit once, with its traced lineage.

    A unit found more than once keeps the finding with the most
    support, then the most uses; a unit whose SQL does not trace is
    dropped.

    Args:
        findings: The findings, in any order.
        source: The configured name of the source.
        dialect: The SQL dialect of the source.
        catalog: The column names of each table, by its name.
        memo: Each SQL's recorded lineage, or None when it does not
            trace, kept for builds of the same source, dialect and
            catalog; read and extended in place. None to trace every
            unit afresh.

    Returns:
        Each kept finding with the lineage extension recorded for
        its SQL, the best supported first, then the most used, then
        by kind and SQL.
    """
    chosen: dict[tuple[str, str], Finding] = {}
    for finding in sorted(
        findings,
        key=lambda found: (
            -found.support,
            -found.uses,
            found.unit.kind,
            found.unit.sql,
        ),
    ):
        chosen.setdefault((finding.unit.kind, finding.unit.sql), finding)
    kept = {} if memo is None else memo
    traced = []
    for finding in chosen.values():
        sql = finding.unit.sql
        if sql not in kept:
            kept[sql] = recorded(sql, source, dialect, catalog)
        found = kept[sql]
        if found is not None:
            traced.append((finding, found))
    return traced


def recorded(
    sql: str,
    source: str,
    dialect: str,
    catalog: Mapping[str, Iterable[str]],
) -> Mapping[str, object] | None:
    """Traces one unit's SQL to the lineage a definition records.

    Args:
        sql: The unit's SQL.
        source: The configured name of the source.
        dialect: The SQL dialect of the source.
        catalog: The column names of each table, by its name.

    Returns:
        The lineage extension, or None when the SQL does not trace.
    """
    bare = values.Concept(
        path="", kind=KIND, extensions={definition.RUNTIME: dialect}
    )
    try:
        derived = definition.derive(bare, sql, catalog, source)
    except errors.Invalid:
        return None
    found = derived.extensions[definition.KEY]
    assert isinstance(found, Mapping)  # derive writes a mapping.
    return found


def rivals(found: Sequence[Finding]) -> list[dict[int, list[str]]]:
    """Finds the findings that share a name with each finding.

    A finding's names are its title phrase and its terms.

    Args:
        found: The findings.

    Returns:
        For each finding, the position of every other finding that
        shares a name with it, with the names they share, sorted.
    """
    holders: dict[str, list[int]] = collections.defaultdict(list)
    for position, finding in enumerate(found):
        for name in {phrase(finding), *finding.terms}:
            holders[name].append(position)
    shared: list[dict[int, list[str]]] = [{} for _ in found]
    for name in sorted(holders):
        for one in holders[name]:
            for other in holders[name]:
                if one != other:
                    shared[one].setdefault(other, []).append(name)
    return shared


def annotate(
    concept: values.Concept, findings: Iterable[Finding]
) -> values.Concept:
    """Lists in a table's concept the units past queries took over it.

    Args:
        concept: The concept bound to the table.
        findings: Units found in query history, in any order.

    Returns:
        The concept with a "# Past uses" section, one bullet per
        unit other than a path that reads a column of the table, the
        best supported first and at most six, each with its title
        phrase and its support in brackets, and with the title
        phrase of each added to its tags; the same concept when it
        is bound to nothing or no unit reads its table.
    """
    if concept.binding is None:
        return concept
    table = concept.binding.name
    chosen = sorted(
        (
            finding
            for finding in findings
            if finding.unit.kind != "path"
            and any(
                units.owner(column) == table for column in finding.unit.columns
            )
        ),
        key=lambda found: (-found.support, -found.uses, found.unit.text),
    )[:USES]
    if not chosen:
        return concept
    lines = ["# Past uses", ""]
    named = []
    for finding in chosen:
        line = f"- `{finding.unit.text}`"
        if finding.phrases and finding.phrases[0] != label(finding.unit):
            line += f": {finding.phrases[0]}"
            named.append(finding.phrases[0])
        lines.append(f"{line} ({finding.support})")
    return dataclasses.replace(
        concept,
        body=concept.body + "\n" + "\n".join(lines) + "\n",
        tags=tuple(dict.fromkeys((*concept.tags, *named))),
    )


def draft(
    findings: Iterable[Finding],
    source: str,
    dialect: str,
    catalog: Mapping[str, Iterable[str]],
    event: values.Event,
    held: Iterable[Finding] = (),
) -> list[values.Concept]:
    """Drafts a definition concept for each distinct unit found.

    Args:
        findings: The findings, from history, the dictionary or both.
        source: The configured name of the source they are about.
        dialect: The SQL dialect of the source, recorded as the
            definition's runtime.
        catalog: The column names of each table, by its name.
        event: The generated event every draft carries.
        held: Findings that do not stand as definitions, listed only
            as alternatives of those that share their words.

    Returns:
        One DRAFT Attested Computation per distinct unit whose SQL
        traces, the best supported first. Findings that share a title
        phrase or a term list each other as alternatives, the best
        supported first.
    """
    traced = trace(findings, source, dialect, catalog)
    return write(traced, source, dialect, event, held)


def write(
    traced: Sequence[tuple[Finding, Mapping[str, object]]],
    source: str,
    dialect: str,
    event: values.Event,
    held: Iterable[Finding] = (),
) -> list[values.Concept]:
    """Writes a definition concept for each unit already traced.

    Args:
        traced: Each distinct finding with its recorded lineage, as
            trace returns them.
        source: The configured name of the source they are about.
        dialect: The SQL dialect of the source, recorded as the
            definition's runtime.
        event: The generated event every draft carries.
        held: Findings that do not stand as definitions, listed only
            as alternatives of those that share their words.

    Returns:
        The concepts, as draft describes them.
    """
    found = [finding for finding, _ in traced]
    drafted = {(finding.unit.kind, finding.unit.sql) for finding in found}
    everyone = found + [
        finding
        for finding in held
        if (finding.unit.kind, finding.unit.sql) not in drafted
    ]
    paths = place(found, source)
    shared = rivals(everyone)
    concepts = []
    for position, (finding, lineage) in enumerate(traced):
        ranked = sorted(
            shared[position].items(),
            key=lambda pair: (-everyone[pair[0]].support, pair[0]),
        )
        linked = [paths[other] for other, _ in ranked if other < len(found)]
        others = [
            mention(
                everyone[other],
                paths[other] if other < len(found) else "",
                words,
            )
            for other, words in ranked
        ]
        extensions: dict[str, object] = {
            definition.RUNTIME: dialect,
            definition.COMPUTATION: finding.unit.sql,
            EXTENSION: record(finding),
        }
        if linked:
            extensions[ALTERNATIVES] = linked
        extensions[definition.KEY] = lineage
        text = body(finding, entitle(finding), others)
        concepts.append(
            values.Concept(
                path=paths[position],
                kind=KIND,
                title=entitle(finding),
                description=describe(finding.unit),
                body=text,
                tags=finding.phrases[1 : TAGS + 1],
                links=links.paths(paths[position], text),
                generated=event,
                status=values.Status.DRAFT,
                extensions=extensions,
            )
        )
    return concepts

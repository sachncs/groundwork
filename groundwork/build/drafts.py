# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Drafts: concept text written from declared facts.

The Drafter turns one surveyed asset into a draft concept. Declared
facts come first: names, types, keys, the source's descriptions and
its declared references. A writer then adds a description, tags and
one line per column, at most fifty columns per prompt.

Prompts carry metadata only, never a value from the data. A sensitive
column contributes its name and type but not its description, since
a description may quote a value, and a restricted asset is described
only by its structure. A column is sensitive when the source tags it
or when its name matches a pattern in a loaded pack's sensitivity
rules, and an asset is restricted when the source says so or when its
name matches a pack's restricted glob; the drafter holds the packs
for the build. The packs' redaction patterns are applied to the text
of every concept the build writes, so a value a pack forbids never
reaches the bundle.

Typical use:

    >>> from groundwork.build import drafts
    >>> from groundwork.core import values
    >>> asset = values.Asset(source="warehouse",
    ...                      name="acme.sales.orders", kind="table")
    >>> drafts.place(asset), drafts.kind(asset)
    ('bigquery/acme/sales/orders', 'BigQuery Table')
    >>> columns = [values.Column(f"c{n}", "STRING") for n in range(120)]
    >>> [len(batch) for batch in drafts.batches(columns)]
    [50, 50, 20]
"""

import dataclasses
import datetime
import json
import re
from collections.abc import Callable, Mapping, Sequence

from groundwork.build import domain
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.packs import pack
from groundwork.packs import redaction

BATCH = 50
COMMA = ", "
TAGS = 8
LENGTH = 400
KINDS = (
    ("table", "bigquery", "BigQuery Table"),
    ("view", "bigquery", "BigQuery Table"),
    ("log", "logging", "Log Stream"),
    ("prefix", "storage", "GCS Dataset"),
    ("document", "documents", "Document"),
)
SEPARATOR = re.compile(r"[./]+")
UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")
LINES = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "description": {"type": "string"},
        },
        "required": ["name", "description"],
    },
}
SUMMARY: Mapping[str, object] = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "columns": LINES,
    },
    "required": ["description", "tags", "columns"],
}
COLUMNS: Mapping[str, object] = {
    "type": "object",
    "properties": {"columns": LINES},
    "required": ["columns"],
}


def now() -> datetime.datetime:
    """Reads the clock.

    Returns:
        The current moment in UTC.
    """
    return datetime.datetime.now(datetime.timezone.utc)


def kind(asset: values.Asset) -> str:
    """Names the OKF type of the concept that describes an asset.

    Args:
        asset: The asset.

    Returns:
        The type, such as "BigQuery Table" or "Log Stream".
    """
    for name, _, label in KINDS:
        if asset.kind == name:
            return label
    return "Asset"


def place(asset: values.Asset) -> str:
    """Chooses the concept ID of the concept that describes an asset.

    Args:
        asset: The asset.

    Returns:
        The folder of the asset's kind followed by the parts of its
        name, such as "bigquery/acme/sales/orders".

    Raises:
        groundwork.core.errors.Invalid: The name has no usable part.
    """
    folder = next(
        (where for name, where, _ in KINDS if asset.kind == name), "assets"
    )
    address = asset.name.split("://", 1)[-1]
    parts = [
        UNSAFE.sub("-", part).strip("-") for part in SEPARATOR.split(address)
    ]
    parts = [part for part in parts if part]
    if not parts:
        raise errors.Invalid(f"no concept ID for asset {asset.name!r}")
    return "/".join([folder, *parts])


def title(asset: values.Asset) -> str:
    """Names an asset for people: the last part of its name.

    Args:
        asset: The asset.

    Returns:
        The last dotted or slashed part of the name.
    """
    parts = [part for part in SEPARATOR.split(asset.name) if part]
    return parts[-1] if parts else asset.name


def batches(
    columns: Sequence[values.Column],
) -> list[tuple[values.Column, ...]]:
    """Splits columns into the batches that each fit one prompt.

    Args:
        columns: The asset's columns, in source order.

    Returns:
        Batches of at most fifty columns; one empty batch when there
        are no columns, so the asset is still described.
    """
    if not columns:
        return [()]
    return [
        tuple(columns[start : start + BATCH])
        for start in range(0, len(columns), BATCH)
    ]


def flat(text: object, limit: int = LENGTH) -> str:
    """Reduces model or source text to one bounded line.

    Args:
        text: The text; anything else counts as empty.
        limit: The longest line kept.

    Returns:
        The text with whitespace collapsed, cut to the limit.
    """
    if not isinstance(text, str):
        return ""
    return " ".join(text.split())[:limit]


def line(column: values.Column) -> str:
    """Writes the declared facts of one column for a prompt.

    A sensitive column's description is left out, since it may
    quote a value.

    Args:
        column: The column.

    Returns:
        One bullet with the name, type, marks and description.
    """
    marks = [column.kind]
    if column.key:
        marks.append("key")
    if column.sensitive:
        marks.append("sensitive")
    head = f"- {column.name} ({COMMA.join(marks)})"
    described = "" if column.sensitive else flat(column.description)
    return f"{head}: {described}" if described else head


def prompt(
    asset: values.Asset, batch: Sequence[values.Column], first: bool
) -> str:
    """Writes the prompt for one batch of an asset's columns.

    Args:
        asset: The asset.
        batch: The columns this prompt covers.
        first: True for the prompt that also asks for the asset's
            description and tags.

    Returns:
        The prompt, holding declared metadata only.
    """
    facts = [
        "You describe one data asset for a catalog.",
        "Use only the declared facts below; never invent values.",
        f"Asset: {asset.name}",
        f"Kind: {asset.kind}",
    ]
    if flat(asset.description):
        facts.append(f"Declared description: {flat(asset.description)}")
    if asset.restricted:
        facts.append("Access: row-level security applies.")
    for reference in asset.references:
        facts.append(
            f"Declared reference: {reference.column} ->"
            f" {reference.target}.{reference.field}"
        )
    facts.append("Columns:" if batch else "Columns: none declared.")
    facts.extend(line(column) for column in batch)
    if first:
        facts.append(
            "Write a description of one or two sentences, up to"
            f" {TAGS} search tags, and one short description for"
            " each column listed."
        )
    else:
        facts.append("Write one short description for each column listed.")
    return "\n".join(facts) + "\n"


def parse(text: str, name: str) -> dict[str, object]:
    """Reads a writer's JSON reply.

    Args:
        text: The reply.
        name: The asset's name, for the error message.

    Returns:
        The reply's object.

    Raises:
        groundwork.core.errors.Invalid: The reply is not a JSON
            object.
    """
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as failure:
        raise errors.Invalid(f"no JSON drafted for {name}") from failure
    if not isinstance(parsed, dict):
        raise errors.Invalid(f"no JSON object drafted for {name}")
    return parsed


def notes(
    reply: Mapping[str, object], batch: Sequence[values.Column]
) -> dict[str, str]:
    """Reads the column descriptions a reply holds for a batch.

    Args:
        reply: The parsed reply.
        batch: The columns the prompt listed.

    Returns:
        Each listed column's name with its drafted description;
        names the prompt did not list are ignored.
    """
    listed = {column.name for column in batch}
    found: dict[str, str] = {}
    entries = reply.get("columns")
    if not isinstance(entries, list):
        return found
    for entry in entries:
        if isinstance(entry, dict) and entry.get("name") in listed:
            found[str(entry["name"])] = flat(entry.get("description"))
    return found


def labels(value: object) -> tuple[str, ...]:
    """Cleans drafted tags: trimmed, lower case, unique and few.

    Args:
        value: The reply's tags.

    Returns:
        At most eight tags, in the order drafted.
    """
    if not isinstance(value, list):
        return ()
    found: dict[str, None] = {}
    for entry in value:
        tag = flat(entry, 40).lower()
        if tag:
            found.setdefault(tag)
    return tuple(found)[:TAGS]


def cell(text: str) -> str:
    """Escapes text for one cell of a Markdown table.

    Args:
        text: The text.

    Returns:
        The text on one line with pipes escaped.
    """
    return flat(text).replace("|", "\\|")


def schema(
    columns: Sequence[values.Column], drafted: Mapping[str, str]
) -> str:
    """Writes the "# Schema" section of a concept body.

    A declared description wins over a drafted one, except for a
    sensitive column, whose declared description is never written.

    Args:
        columns: The asset's columns.
        drafted: The drafted description of each column.

    Returns:
        The section: a heading and a table with one row per column.
    """
    if not columns:
        return "# Schema\n\nNo columns are declared.\n"
    rows = [
        "| Column | Type | Notes | Description |",
        "|---|---|---|---|",
    ]
    for column in columns:
        marks = [
            mark
            for mark, flag in (
                ("key", column.key),
                ("sensitive", column.sensitive),
            )
            if flag
        ]
        declared = "" if column.sensitive else column.description
        described = flat(declared) or drafted.get(column.name, "")
        rows.append(
            f"| `{cell(column.name)}` | {cell(column.kind)}"
            f" | {COMMA.join(marks)} | {cell(described)} |"
        )
    return "# Schema\n\n" + "\n".join(rows) + "\n"


class Drafter:
    """Writes draft concepts from declared facts and a writer's text.

    Attributes:
        writer: The language model that drafts text.
        producer: The producer named in generated events.
        clock: Reads the current moment.
        packs: The loaded domain packs. Their sensitivity rules mark
            columns and assets here, and the builder publishes their
            glossary and metrics.
        rules: The column-name patterns the packs mark sensitive.
        globs: The asset-name globs the packs mark restricted.
        redactor: Redacts the text the packs' patterns forbid.
    """

    def __init__(
        self,
        writer: seams.Writer,
        producer: str,
        clock: Callable[[], datetime.datetime] = now,
        packs: Sequence[pack.Pack] = (),
    ) -> None:
        """Creates the drafter.

        Args:
            writer: The language model that drafts text.
            producer: The producer named in generated events.
            clock: Reads the current moment.
            packs: The loaded domain packs; none by default.
        """
        self.writer = writer
        self.producer = producer
        self.clock = clock
        self.packs = tuple(packs)
        self.rules = domain.rules(self.packs)
        self.globs = domain.globs(self.packs)
        self.redactor = redaction.Redactor.gather(self.packs)

    def mark(self, asset: values.Asset) -> values.Asset:
        """Applies the packs' sensitivity rules to an asset.

        Args:
            asset: The asset as the source surveyed it.

        Returns:
            The asset with every column a pack pattern names marked
            sensitive, and marked restricted when a pack glob names
            it; the same asset when nothing matches.
        """
        marked = domain.mark(asset, self.rules)
        return domain.restrict(marked, self.globs)

    def redact(self, concept: values.Concept) -> values.Concept:
        """Removes the text the packs forbid from a concept.

        Args:
            concept: A concept the build is about to write.

        Returns:
            The concept with its title, description, body and tags
            redacted; the same concept when nothing matched.
        """
        clean = self.redactor.redact
        redacted = dataclasses.replace(
            concept,
            title=clean(concept.title),
            description=clean(concept.description),
            body=clean(concept.body),
            tags=tuple(clean(tag) for tag in concept.tags),
        )
        return concept if redacted == concept else redacted

    def draft(self, asset: values.Asset) -> values.Concept:
        """Drafts the concept that describes one asset.

        Calls the writer once per batch of at most fifty columns.
        Columns the packs' rules name are treated as sensitive.

        Args:
            asset: The asset.

        Returns:
            A DRAFT concept with a generated event, the drafted
            description and tags, a "# Schema" table and the binding.

        Raises:
            groundwork.core.errors.Invalid: A reply is not a JSON
                object, or the asset has no usable concept ID.
        """
        asset = self.mark(asset)
        drafted: dict[str, str] = {}
        summary: dict[str, object] = {}
        for number, batch in enumerate(batches(asset.columns)):
            first = number == 0
            text = self.writer.write(
                prompt(asset, batch, first), SUMMARY if first else COLUMNS
            )
            reply = parse(text, asset.name)
            if first:
                summary = reply
            drafted.update(notes(reply, batch))
        return self.written(asset, drafted, summary)

    def plain(self, asset: values.Asset) -> values.Concept:
        """Drafts an asset's concept without the writer.

        The concept a draft falls back to when the writer fails: the
        same schema, with each column's own description, and the
        asset's own description, so a table is never left out of the
        bundle because a reply could not be read.

        Args:
            asset: The asset.

        Returns:
            A DRAFT concept, as draft writes one, with no drafted
            words.

        Raises:
            groundwork.core.errors.Invalid: The asset has no usable
                concept ID.
        """
        return self.written(self.mark(asset), {}, {})

    def written(
        self,
        asset: values.Asset,
        drafted: Mapping[str, str],
        summary: Mapping[str, object],
    ) -> values.Concept:
        """Writes an asset's concept from what was drafted for it.

        Args:
            asset: The asset, marked by the packs' rules.
            drafted: Each column's drafted note, by name.
            summary: The first reply: the description and tags.

        Returns:
            The DRAFT concept.

        Raises:
            groundwork.core.errors.Invalid: The asset has no usable
                concept ID.
        """
        path = place(asset)
        name = title(asset)
        description = (
            flat(summary.get("description"))
            or flat(asset.description)
            or f"The {asset.kind} {asset.name}."
        )
        body = f"# {name}\n\n{description}\n\n" + schema(
            asset.columns, drafted
        )
        return values.Concept(
            path=path,
            kind=kind(asset),
            title=name,
            description=description,
            body=body,
            binding=values.Binding(
                source=asset.source, kind=asset.kind, name=asset.name
            ),
            tags=labels(summary.get("tags")),
            generated=values.Event(
                by=f"{self.producer}/{self.writer.name}", at=self.clock()
            ),
            status=values.Status.DRAFT,
        )

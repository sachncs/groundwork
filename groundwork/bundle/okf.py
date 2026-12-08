# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
r"""OKF: turning concept files into concepts and back.

This is the boundary where OKF's own key names, such as stale_after
and x-groundwork-binding, meet the one-word fields of values.Concept.
Reading is lenient: null, an empty string and an empty list count as
absent, a moment that cannot be read never vouches for anything, and
keys this code does not model are kept as extensions. Writing is
conservative: a key whose meaning did not change keeps its original
text, and unknown keys are written back verbatim.

Typical use:

    >>> from groundwork.bundle import okf
    >>> text = "---\ntype: Reference\ntitle: PAT\nx-owner: ana\n---\nHi\n"
    >>> concept = okf.decode("glossary/pat", text)
    >>> concept.title, dict(concept.extensions)
    ('PAT', {'x-owner': 'ana'})
    >>> okf.encode(concept, text) == text
    True
"""

import datetime
from collections.abc import Iterator, Mapping

from groundwork.bundle import frontmatter
from groundwork.bundle import links
from groundwork.bundle import timestamps
from groundwork.core import errors
from groundwork.core import values

BINDING = "x-groundwork-binding"
LEASE = "stale_after"
ORDER = (
    "type",
    "title",
    "description",
    "resource",
    "tags",
    "sources",
    "generated",
    "verified",
    "status",
    "superseded_by",
    LEASE,
    BINDING,
)
MODELED = frozenset(
    ("type", "title", "description", "tags", "generated", "verified")
    + ("status", LEASE, BINDING)
)
STATUSES = frozenset(status.value for status in values.Status)


def absent(value: object) -> bool:
    """Reports whether a frontmatter value counts as missing.

    Args:
        value: A parsed frontmatter value.

    Returns:
        True for null, an empty string and an empty list.
    """
    return value is None or value == "" or value == []


def decode(path: str, text: str) -> values.Concept | None:
    """Reads a concept from the text of its file.

    Args:
        path: The concept ID, the bundle path without ".md".
        text: The whole file.

    Returns:
        The concept, or None when the file has no frontmatter or the
        frontmatter has no non-empty type.

    Raises:
        groundwork.core.errors.Invalid: The frontmatter is not valid
            YAML, is not a mapping, or repeats a key.
    """
    inner, body = frontmatter.split(text)
    if inner is None:
        return None
    return build(path, frontmatter.parse(inner), body)


def build(
    path: str, header: frontmatter.Header, body: str
) -> values.Concept | None:
    """Builds a concept from a parsed header and its body.

    Args:
        path: The concept ID.
        header: The parsed frontmatter.
        body: The Markdown body after the frontmatter.

    Returns:
        The concept, or None when the header has no non-empty type.
    """
    fields = header.fields
    kind = fields.get("type")
    if not isinstance(kind, str) or not kind.strip():
        return None
    return values.Concept(
        path=path,
        kind=kind,
        title=plain(fields.get("title")),
        description=plain(fields.get("description")),
        body=body,
        binding=binding(fields.get(BINDING)),
        tags=words(fields.get("tags")),
        links=links.paths(path, body),
        generated=event(fields.get("generated"), timestamps.FUTURE),
        verified=events(fields.get("verified")),
        status=lifecycle(fields.get("status")),
        lease=lease(fields.get(LEASE)),
        extensions={
            key: value for key, value in fields.items() if key not in MODELED
        },
    )


def plain(value: object) -> str:
    """Reads a scalar frontmatter value as text.

    Args:
        value: A parsed frontmatter value.

    Returns:
        The text, or an empty string for absent values, lists and
        mappings.
    """
    if absent(value) or isinstance(value, (list, dict)):
        return ""
    return str(value)


def words(value: object) -> tuple[str, ...]:
    """Reads tags, keeping a lone string whole rather than splitting it.

    Args:
        value: The parsed tags value.

    Returns:
        The tags, without absent entries.
    """
    if isinstance(value, list):
        return tuple(plain(entry) for entry in value if plain(entry))
    single = plain(value)
    return (single,) if single else ()


def event(
    value: object, fallback: datetime.datetime | None
) -> values.Event | None:
    """Reads one {by, at} event.

    Args:
        value: The parsed event mapping.
        fallback: The moment to use when "at" cannot be read, or
            None to drop such an event.

    Returns:
        The event, or None when there is no actor or no usable moment.
    """
    if not isinstance(value, dict):
        return None
    actor = plain(value.get("by"))
    when = timestamps.parse(value.get("at")) or fallback
    if not actor or when is None:
        return None
    return values.Event(by=actor, at=when)


def events(value: object) -> tuple[values.Event, ...]:
    """Reads verification events, oldest first.

    A single mapping is read as a list of one. Events without an
    actor or a readable moment are left out, so they never vouch.

    Args:
        value: The parsed verified value.

    Returns:
        The readable events, oldest first.
    """
    entries = [value] if isinstance(value, dict) else value
    if not isinstance(entries, list):
        return ()
    found = [event(entry, None) for entry in entries]
    return tuple(
        sorted(
            (entry for entry in found if entry is not None),
            key=lambda entry: entry.at,
        )
    )


def lifecycle(value: object) -> values.Status:
    """Reads the status, treating any unknown value as not stable.

    Args:
        value: The parsed status value.

    Returns:
        STABLE when absent, the named status when known, else DRAFT.
    """
    if absent(value):
        return values.Status.STABLE
    if isinstance(value, str) and value in STATUSES:
        return values.Status(value)
    return values.Status.DRAFT


def lease(value: object) -> datetime.datetime | None:
    """Reads stale_after, treating an unreadable value as long past.

    Args:
        value: The parsed stale_after value.

    Returns:
        The moment, None when absent, or the earliest moment when the
        value cannot be read, so the concept is never fresh.
    """
    if absent(value):
        return None
    return timestamps.parse(value) or timestamps.PAST


def binding(value: object) -> values.Binding | None:
    """Reads the x-groundwork-binding extension.

    Args:
        value: The parsed binding mapping.

    Returns:
        The binding, or None when it is missing or names no asset.
    """
    if not isinstance(value, dict) or not plain(value.get("name")):
        return None
    marks = value.get("fingerprint")
    fingerprint = None
    if isinstance(marks, dict):
        fingerprint = values.Fingerprint(
            identity=plain(marks.get("identity")),
            structure=plain(marks.get("structure")),
            meaning=plain(marks.get("meaning")),
        )
    return values.Binding(
        source=plain(value.get("source")),
        kind=plain(value.get("kind")),
        name=plain(value.get("name")),
        fingerprint=fingerprint,
    )


def model(concept: values.Concept) -> dict[str, object]:
    """Lists the modeled meaning of a concept, keyed by OKF key.

    Args:
        concept: The concept.

    Returns:
        Each modeled key with the field it maps to, for comparing two
        versions of a concept key by key.
    """
    return {
        "type": concept.kind,
        "title": concept.title,
        "description": concept.description,
        "tags": concept.tags,
        "generated": concept.generated,
        "verified": concept.verified,
        "status": concept.status,
        LEASE: concept.lease,
        BINDING: concept.binding,
    }


def fresh(concept: values.Concept) -> dict[str, object]:
    """Writes the modeled fields of a concept as frontmatter values.

    Args:
        concept: The concept.

    Returns:
        Each modeled key with its YAML value, or None when the field
        is absent and the key should not be written.
    """
    stable = concept.status is values.Status.STABLE
    return {
        "type": concept.kind or None,
        "title": concept.title or None,
        "description": concept.description or None,
        "tags": list(concept.tags) or None,
        "generated": moment(concept.generated),
        "verified": [moment(entry) for entry in concept.verified] or None,
        "status": None if stable else concept.status.value,
        LEASE: timestamps.render(concept.lease) if concept.lease else None,
        BINDING: mapping(concept.binding),
    }


def moment(entry: values.Event | None) -> dict[str, str] | None:
    """Writes an event as an OKF {by, at} mapping.

    Args:
        entry: The event, if any.

    Returns:
        The mapping, or None when there is no event.
    """
    if entry is None:
        return None
    return {"by": entry.by, "at": timestamps.render(entry.at)}


def mapping(link: values.Binding | None) -> dict[str, object] | None:
    """Writes a binding as the x-groundwork-binding mapping.

    Args:
        link: The binding, if any.

    Returns:
        The mapping, or None when there is no binding.
    """
    if link is None:
        return None
    written: dict[str, object] = {
        "source": link.source,
        "kind": link.kind,
        "name": link.name,
    }
    if link.fingerprint is not None:
        written["fingerprint"] = {
            "identity": link.fingerprint.identity,
            "structure": link.fingerprint.structure,
            "meaning": link.fingerprint.meaning,
        }
    return written


def encode(concept: values.Concept, original: str | None = None) -> str:
    """Writes a concept as file text, keeping what did not change.

    Modeled keys whose meaning is unchanged from the original file,
    and extensions whose value is unchanged, keep their original
    text. Keys keep their original order; new keys follow in OKF's
    usual order, then new extensions in the order given.

    Args:
        concept: The concept to write.
        original: The current text of the concept's file, if any.

    Returns:
        The complete file text: fenced frontmatter, then the body.
    """
    header, before = previous(concept.path, original)
    after = model(concept)
    written = fresh(concept)
    fields: dict[str, object] = {}
    for key in order(header.fields, concept.extensions):
        if key in MODELED:
            if (
                before is not None
                and key in header.fields
                and model(before)[key] == after[key]
            ):
                fields[key] = header.fields[key]
            elif written[key] is not None:
                fields[key] = written[key]
        elif key in concept.extensions:
            fields[key] = concept.extensions[key]
    front = frontmatter.dump(fields, header)
    return f"{frontmatter.FENCE}\n{front}{frontmatter.FENCE}\n{concept.body}"


def previous(
    path: str, original: str | None
) -> tuple[frontmatter.Header, values.Concept | None]:
    """Reads the header and concept a file held before a write.

    Args:
        path: The concept ID being written.
        original: The current file text, if any.

    Returns:
        The original header, empty when there is none or it cannot be
        read, and the concept it described, if any.
    """
    if original is None:
        return frontmatter.Header(), None
    inner, _ = frontmatter.split(original)
    if inner is None:
        return frontmatter.Header(), None
    try:
        header = frontmatter.parse(inner)
    except errors.Invalid:
        return frontmatter.Header(), None
    return header, build(path, header, "")


def order(
    original: Mapping[str, object], extensions: Mapping[str, object]
) -> Iterator[str]:
    """Yields every key a write may emit, in the order to emit them.

    Args:
        original: The original header's fields.
        extensions: The concept's extension keys.

    Yields:
        The original keys first, then modeled keys in OKF's usual
        order, then new extension keys, each once.
    """
    seen: dict[str, None] = {}
    for key in (*original, *ORDER, *extensions):
        if key not in seen:
            seen[key] = None
            yield key

# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
r"""Frontmatter: the YAML header of an OKF file, read and written.

A concept file opens with YAML between two "---" lines. This module
splits that header from the body, parses it while refusing duplicate
keys, and dumps it again. Dumping reuses the original text of every
key whose value did not change, so a write never reformats what it
did not touch, and keys this code does not know keep their place.

Typical use:

    >>> from groundwork.bundle import frontmatter
    >>> header, body = frontmatter.split("---\ntitle: PAT\n---\nHi\n")
    >>> parsed = frontmatter.parse(header)
    >>> parsed.fields
    {'title': 'PAT'}
    >>> frontmatter.dump({"title": "PAT", "tags": ["pat"]}, parsed)
    'title: PAT\ntags:\n- pat\n'
"""

import dataclasses
from collections.abc import Mapping

import yaml

from groundwork.core import errors

FENCE = "---"
Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class Duplicate(errors.Invalid):
    """A YAML mapping in the header repeats a key."""


class Shape(errors.Invalid):
    """The header parsed, but is not a mapping of keys to values."""


@dataclasses.dataclass(frozen=True, slots=True)
class Header:
    """A parsed header, with the original text of each top-level key.

    Attributes:
        fields: The parsed values, in file order.
        segments: The original text of each top-level key, from the
            key to the next key, including trailing comments. Empty
            when the header is written in flow style.
    """

    fields: Mapping[str, object] = dataclasses.field(default_factory=dict)
    segments: Mapping[str, str] = dataclasses.field(default_factory=dict)


def split(text: str) -> tuple[str | None, str]:
    """Separates the frontmatter of a file from its body.

    Args:
        text: The whole file.

    Returns:
        The header text between the fences, ending in a newline when
        not empty, or None when the file has no frontmatter; and the
        body after the closing fence.
    """
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip() != FENCE:
        return None, text
    for number, line in enumerate(lines[1:], start=1):
        if line.rstrip() == FENCE:
            return "".join(lines[1:number]), "".join(lines[number + 1 :])
    return None, text


def parse(text: str) -> Header:
    """Parses header text into ordered fields and original segments.

    Args:
        text: The YAML between the fences.

    Returns:
        The header. An empty document gives an empty header.

    Raises:
        Duplicate: A mapping anywhere in the header repeats a key.
        Shape: The document is not a mapping with text keys.
        groundwork.core.errors.Invalid: The text is not valid YAML.
    """
    loader = Loader(text)
    try:
        node = loader.get_single_node()
        if node is None:
            return Header()
        check(node)
        fields = loader.construct_document(node)
    except yaml.YAMLError as error:
        raise errors.Invalid(f"frontmatter is not YAML: {error}") from error
    finally:
        loader.dispose()
    if not isinstance(fields, dict) or not all(
        isinstance(key, str) for key in fields
    ):
        raise Shape("frontmatter is not a mapping of keys to values")
    return Header(fields=fields, segments=segment(text, node))


def check(node: yaml.Node) -> None:
    """Refuses any mapping, at any depth, that repeats a key.

    Args:
        node: A composed YAML node.

    Raises:
        Duplicate: Some mapping repeats a scalar key.
    """
    if isinstance(node, yaml.MappingNode):
        seen: set[str] = set()
        for key, value in node.value:
            if isinstance(key, yaml.ScalarNode):
                if key.value in seen:
                    raise Duplicate(f"duplicate key {key.value!r}")
                seen.add(key.value)
            check(value)
    elif isinstance(node, yaml.SequenceNode):
        for child in node.value:
            check(child)


def segment(text: str, node: yaml.Node) -> dict[str, str]:
    """Cuts the header text into one piece per top-level key.

    Each piece runs from the end of the previous piece to the start
    of the next key, so leading comments stay with the first key and
    trailing comments with the key above them.

    Args:
        text: The YAML between the fences.
        node: The composed root node of that text.

    Returns:
        The text of each key, ending in a newline. Empty for a flow
        mapping, whose keys share lines.
    """
    if not isinstance(node, yaml.MappingNode) or node.flow_style:
        return {}
    starts = [key.start_mark.index for key, _ in node.value]
    ends = starts[1:] + [len(text)]
    pieces: dict[str, str] = {}
    previous = 0
    for (key, _), end in zip(node.value, ends):
        piece = text[previous:end]
        pieces[str(key.value)] = (
            piece if piece.endswith("\n") else piece + "\n"
        )
        previous = end
    return pieces


def dump(fields: Mapping[str, object], original: Header | None = None) -> str:
    """Writes fields as header text, reusing unchanged original text.

    A key keeps its original text when the original header holds the
    same key with an equal value. Every other key is written by YAML
    in block style, in the order given.

    Args:
        fields: The values to write, in the order to write them.
        original: The header the file had before, if any.

    Returns:
        The YAML between the fences, ending in a newline, or an empty
        string when there are no fields.
    """
    parts = []
    for key, value in fields.items():
        if original is not None and same(original, key, value):
            parts.append(original.segments[key])
        else:
            parts.append(
                yaml.safe_dump(
                    {key: value},
                    sort_keys=False,
                    allow_unicode=True,
                    default_flow_style=False,
                )
            )
    return "".join(parts)


def same(original: Header, key: str, value: object) -> bool:
    """Reports whether a value is unchanged from the original header.

    Args:
        original: The header the file had before.
        key: The top-level key.
        value: The value about to be written.

    Returns:
        True when the original text of the key can be reused.
    """
    if key not in original.segments or key not in original.fields:
        return False
    before = original.fields[key]
    return type(before) is type(value) and before == value

# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: splitting, parsing and dumping frontmatter."""

import pytest

from groundwork.bundle import frontmatter
from groundwork.core import errors

HEADER = """# Leading comment
type:   Reference   # odd spacing
title: 'PAT'
x-custom:
  nested: [1, 2]
# Trailing comment
"""


def test_split() -> None:
    """Frontmatter needs an opening and a closing fence."""
    assert frontmatter.split("---\na: 1\n---\nBody\n") == ("a: 1\n", "Body\n")
    assert frontmatter.split("---\na: 1\n---") == ("a: 1\n", "")
    assert frontmatter.split("---\n---\nBody") == ("", "Body")
    assert frontmatter.split("Body\n") == (None, "Body\n")
    assert frontmatter.split("---\na: 1\n") == (None, "---\na: 1\n")
    assert frontmatter.split("") == (None, "")


def test_parse() -> None:
    """Fields keep file order and each key keeps its original text."""
    header = frontmatter.parse(HEADER)
    assert list(header.fields) == ["type", "title", "x-custom"]
    assert header.fields["x-custom"] == {"nested": [1, 2]}
    assert header.segments["type"] == (
        "# Leading comment\ntype:   Reference   # odd spacing\n"
    )
    assert header.segments["title"] == "title: 'PAT'\n"
    assert header.segments["x-custom"].endswith("# Trailing comment\n")
    assert "".join(header.segments.values()) == HEADER


def test_empty() -> None:
    """An empty or comment-only header has no fields."""
    assert frontmatter.parse("") == frontmatter.Header()
    assert not frontmatter.parse("# only a comment\n").fields


def test_duplicate() -> None:
    """Repeated keys are refused at the top level and when nested."""
    with pytest.raises(frontmatter.Duplicate):
        frontmatter.parse("title: a\ntitle: b\n")
    with pytest.raises(frontmatter.Duplicate):
        frontmatter.parse("generated:\n  by: a\n  by: b\n")
    with pytest.raises(frontmatter.Duplicate):
        frontmatter.parse("verified:\n- {by: a, by: b}\n")


def test_shape() -> None:
    """A header must be a mapping with text keys."""
    with pytest.raises(frontmatter.Shape):
        frontmatter.parse("- a\n- b\n")
    with pytest.raises(frontmatter.Shape):
        frontmatter.parse("just text\n")
    with pytest.raises(frontmatter.Shape):
        frontmatter.parse("1: one\n")


def test_syntax() -> None:
    """Text that is not YAML is invalid, but neither of the above."""
    with pytest.raises(errors.Invalid) as caught:
        frontmatter.parse("title: [unclosed\n")
    assert not isinstance(
        caught.value, (frontmatter.Duplicate, frontmatter.Shape)
    )


def test_flow() -> None:
    """A flow mapping parses, but has no reusable segments."""
    header = frontmatter.parse("{type: Reference, title: PAT}\n")
    assert header.fields == {"type": "Reference", "title": "PAT"}
    assert not header.segments
    assert frontmatter.dump(header.fields, header) == (
        "type: Reference\ntitle: PAT\n"
    )


def test_dump() -> None:
    """Unchanged keys keep their text; changed and new keys do not."""
    header = frontmatter.parse(HEADER)
    fields = dict(header.fields)
    assert frontmatter.dump(fields, header) == HEADER
    fields["title"] = "Profit after tax"
    fields["tags"] = ["pat"]
    assert frontmatter.dump(fields, header) == (
        "# Leading comment\ntype:   Reference   # odd spacing\n"
        "title: Profit after tax\n"
        "x-custom:\n  nested: [1, 2]\n# Trailing comment\n"
        "tags:\n- pat\n"
    )


def test_types() -> None:
    """A value of another type is not unchanged, even if equal."""
    header = frontmatter.parse("flag: 1\n")
    assert frontmatter.dump({"flag": True}, header) == "flag: true\n"
    assert frontmatter.dump({"flag": 1}) == "flag: 1\n"
    assert frontmatter.dump({}) == ""


def test_version() -> None:
    """Text that looks like a number is quoted when dumped."""
    assert frontmatter.dump({"okf_version": "0.3"}) == "okf_version: '0.3'\n"

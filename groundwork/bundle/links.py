# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Links: the Markdown links that tie concepts into a graph.

OKF links are ordinary Markdown links. A target with a scheme, such
as https:, points outside the bundle. A target that starts with "/"
is read from the bundle root, and any other target from the folder of
the file that holds it. A link that resolves to no file is still
valid OKF; validation only warns about it.

Typical use:

    >>> from groundwork.bundle import links
    >>> [link.target for link in links.extract("See [PAT](../pat.md).")]
    ['../pat.md']
    >>> links.resolve("glossary/fin/margin", "../pat.md")
    'glossary/pat'
    >>> links.resolve("glossary/pat", "/metrics/pat.md#use")
    'metrics/pat'
    >>> links.resolve("glossary/pat", "https://example.com") is None
    True
"""

import dataclasses
import posixpath
import re

PATTERN = re.compile(r"(?<!!)\[([^\]]*)\]\(\s*(<[^>]*>|[^)\s]+)[^)]*\)")
FENCED = re.compile(r"^(```|~~~).*?^\1", re.DOTALL | re.MULTILINE)
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
SUFFIX = ".md"


@dataclasses.dataclass(frozen=True, slots=True)
class Link:
    """One Markdown link as written in a body.

    Attributes:
        text: The link text between the brackets.
        target: The target between the parentheses, unresolved.
    """

    text: str
    target: str


def extract(body: str) -> list[Link]:
    """Finds the links in a Markdown body, in body order.

    Images and links inside fenced code blocks are not links.

    Args:
        body: The Markdown text.

    Returns:
        Every link, including repeats, in the order written.
    """
    prose = FENCED.sub("", body)
    return [
        Link(text=match.group(1).strip(), target=match.group(2).strip("<>"))
        for match in PATTERN.finditer(prose)
    ]


def resolve(path: str, target: str) -> str | None:
    """Turns a link target into the bundle path it points to.

    Args:
        path: The concept ID, or bundle-relative path without ".md",
            of the file that holds the link.
        target: The link target as written.

    Returns:
        The bundle path without ".md", such as "glossary/pat". None
        when the target has a scheme or names only a fragment. A path
        that climbs out of the bundle keeps its leading "..".
    """
    if SCHEME.match(target):
        return None
    address = target.split("#", 1)[0].split("?", 1)[0]
    if not address:
        return None
    if address.startswith("/"):
        joined = address.lstrip("/")
    else:
        joined = posixpath.join(posixpath.dirname(path), address)
    normal = posixpath.normpath(joined) if joined else "."
    if normal.endswith(SUFFIX):
        normal = normal[: -len(SUFFIX)]
    return normal


def paths(path: str, body: str) -> tuple[str, ...]:
    """Lists the bundle paths a body links to, without repeats.

    Args:
        path: The concept ID of the file that holds the body.
        body: The Markdown body.

    Returns:
        The resolved bundle paths, in first-mention order, leaving
        out links that point outside the bundle.
    """
    found: dict[str, None] = {}
    for link in extract(body):
        resolved = resolve(path, link.target)
        if resolved is not None:
            found.setdefault(resolved)
    return tuple(found)

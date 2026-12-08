# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: extracting and resolving Markdown links."""

from groundwork.bundle import links

BODY = """# Orders

See [refunds](refunds.md "Refunds") and [PAT](</glossary/pat.md>).
An image ![chart](chart.png) is not a link. [Docs](https://x.io/a).

```
[code](ignored.md)
```

Again [refunds](./refunds.md#columns).
"""


def test_extract() -> None:
    """Links come out in order; images and code blocks are skipped."""
    found = links.extract(BODY)
    assert [(link.text, link.target) for link in found] == [
        ("refunds", "refunds.md"),
        ("PAT", "/glossary/pat.md"),
        ("Docs", "https://x.io/a"),
        ("refunds", "./refunds.md#columns"),
    ]


def test_relative() -> None:
    """A plain target is read from the linking file's folder."""
    assert links.resolve("sales/orders", "refunds.md") == "sales/refunds"
    assert links.resolve("sales/orders", "../fin/pat.md") == "fin/pat"
    assert links.resolve("orders", "refunds.md") == "refunds"
    assert links.resolve("sales/orders", "pat.sql") == "sales/pat.sql"
    assert links.resolve("sales/orders", "../../out.md") == "../out"


def test_rooted() -> None:
    """A target starting with a slash is read from the bundle root."""
    assert links.resolve("a/b/c", "/glossary/pat.md") == "glossary/pat"
    assert links.resolve("a/b/c", "/glossary/pat.md?x=1#y") == "glossary/pat"
    assert links.resolve("a/b/c", "/") == "."


def test_scheme() -> None:
    """Targets with a scheme, or only a fragment, leave the bundle."""
    assert links.resolve("a/b", "https://example.com/x.md") is None
    assert links.resolve("a/b", "mailto:ana@example.com") is None
    assert links.resolve("a/b", "#section") is None


def test_paths() -> None:
    """Paths are resolved, without repeats or outside targets."""
    assert links.paths("sales/orders", BODY) == (
        "sales/refunds",
        "glossary/pat",
    )

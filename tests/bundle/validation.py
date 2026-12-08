# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: every validation code, and a bundle that has none."""

import pathlib
import tempfile
from collections.abc import Mapping

from groundwork.bundle import validation
from tests.bundle import sample

ERROR = validation.Severity.ERROR
WARNING = validation.Severity.WARNING


def check(files: Mapping[str, str]) -> list[tuple[str, str, str]]:
    """Validates a bundle made of the given files plus a root index.

    Args:
        files: Each bundle-relative path with its text. A root
            index.md is added unless the files name one.

    Returns:
        Each problem as its path, code and severity value.
    """
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        sample.plant(root, {"index.md": sample.ROOT, **files})
        problems = validation.validate(root)
    for problem in problems:
        assert problem.message
    return [
        (problem.path, problem.code, problem.severity.value)
        for problem in problems
    ]


def test_clean() -> None:
    """A well-formed bundle has no problems."""
    assert not check(
        {
            "log.md": "# Log\n\n## 2026-12-01\n\n- Two.\n\n## 2026-11-01\n",
            "sales/index.md": "# sales\n",
            "sales/orders.md": sample.ORDERS,
            "sales/refunds.md": sample.PAT,
            "glossary/pat.md": sample.PAT.replace(
                "Profit after tax.", "See [x](https://x.io) and [all](/)."
            ),
            "notes.md": "No frontmatter, so not a concept.\n",
            "untyped.md": "---\ntitle: Notes\n---\n",
            ".hidden/bad.md": "---\n- x\n---\n",
        }
    )


def test_frontmatter() -> None:
    """Unreadable frontmatter is an error with its own code."""
    assert check(
        {
            "a.md": "---\ntype: [\n---\n",
            "b.md": "---\n- type\n---\n",
            "c.md": "---\ntype: R\ntype: S\n---\n",
        }
    ) == [
        ("a.md", "syntax", "error"),
        ("b.md", "mapping", "error"),
        ("c.md", "duplicate", "error"),
    ]


def test_index() -> None:
    """A sub-folder index.md must not have frontmatter."""
    assert check({"sales/index.md": "---\ntitle: Sales\n---\n"}) == [
        ("sales/index.md", "index", "error")
    ]


def test_log() -> None:
    """log.md has no frontmatter and dated headings, newest first."""
    text = (
        "---\ntitle: Log\n---\n## 2026-11-01\n## 2026-12-01\n"
        "## 2026-12-01\n## Yesterday\n## 2026-02-30\n"
    )
    assert check({"log.md": text}) == [
        ("log.md", "log", "error"),
        ("log.md", "heading", "error"),
        ("log.md", "heading", "error"),
        ("log.md", "heading", "error"),
        ("log.md", "heading", "error"),
    ]


def test_link() -> None:
    """Broken links are warnings; files and folders are not broken."""
    body = (
        "[a](missing.md) [b](/sales/orders.md) [c](pat.sql) [d](/sales)"
        " [e](../../outside.md)\n"
    )
    found = check(
        {
            "glossary/pat.md": sample.PAT + body,
            "glossary/pat.sql": "SELECT 1\n",
            "sales/orders.md": sample.PAT,
        }
    )
    assert found == [
        ("glossary/pat.md", "link", "warning"),
        ("glossary/pat.md", "link", "warning"),
    ]


def test_root() -> None:
    """A missing root index.md or okf_version is a warning."""
    with tempfile.TemporaryDirectory() as folder:
        problems = validation.validate(pathlib.Path(folder))
    assert [(problem.code, problem.severity) for problem in problems] == [
        ("root", WARNING)
    ]
    assert check({"index.md": "# Acme\n"}) == [
        ("index.md", "version", "warning")
    ]
    unquoted = "---\nokf_version: 0.3\n---\n"
    assert check({"index.md": unquoted}) == [
        ("index.md", "version", "warning")
    ]
    assert check({"index.md": "---\nokf_version: [\n---\n"}) == [
        ("index.md", "syntax", "error")
    ]


def test_status() -> None:
    """An unknown status is a warning."""
    text = "---\ntype: R\nstatus: retired\n---\n"
    assert check({"a.md": text}) == [("a.md", "status", "warning")]
    assert not check({"a.md": "---\ntype: R\nstatus: ''\n---\n"})


def test_timestamp() -> None:
    """Every unreadable timestamp is a warning."""
    text = (
        "---\ntype: R\ngenerated: {by: g, at: soon}\n"
        "verified:\n- {by: human:a, at: 2026-12-01T10:00:00}\n"
        "- {by: human:b, at: 2026-12-01}\n- just text\n"
        "stale_after: never\n---\n"
    )
    assert check({"a.md": text}) == [("a.md", "timestamp", "warning")] * 3
    single = "---\ntype: R\nverified: {by: human:a}\n---\n"
    assert check({"b.md": single}) == [("b.md", "timestamp", "warning")]
    assert ERROR is not WARNING

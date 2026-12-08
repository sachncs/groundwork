# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: loading, writing and publishing a bundle folder."""

import dataclasses
import datetime
import pathlib
import tempfile

import pytest

from groundwork.bundle import bundle
from groundwork.bundle import validation
from groundwork.core import errors
from groundwork.core import values
from tests.bundle import sample


def test_load() -> None:
    """Only concepts load: reserved, hidden and broken files do not."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        sample.plant(
            root,
            {
                "index.md": sample.ROOT,
                "log.md": "# Log\n",
                "sales/orders.md": sample.ORDERS,
                "sales/index.md": "# sales\n",
                "glossary/pat.md": sample.PAT,
                "notes.md": "# Not a concept\n",
                "broken.md": "---\ntitle: [\n---\n",
                ".git/x.md": sample.PAT,
                ".drafts/y.md": sample.PAT,
            },
        )
        concepts = bundle.Bundle(root).load()
    assert [concept.path for concept in concepts] == [
        "glossary/pat",
        "sales/orders",
    ]


def test_read() -> None:
    """One concept reads by its ID; anything else is invalid."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        sample.plant(root, {"glossary/pat.md": sample.PAT, "a.md": "Hi\n"})
        shelf = bundle.Bundle(root)
        assert shelf.read("glossary/pat").title == "Profit after tax"
        with pytest.raises(errors.Invalid):
            shelf.read("glossary/missing")
        with pytest.raises(errors.Invalid):
            shelf.read("a")


def test_file() -> None:
    """Concept IDs stay inside the bundle and avoid reserved names."""
    shelf = bundle.Bundle(pathlib.Path("/bundle"))
    assert shelf.file("glossary/pat") == pathlib.Path(
        "/bundle/glossary/pat.md"
    )
    for path in (
        "",
        "/glossary/pat",
        "glossary/../pat",
        "../pat",
        "glossary/./pat",
        "glossary/",
        ".hidden/pat",
        "index",
        "sales/log",
    ):
        with pytest.raises(errors.Invalid):
            shelf.file(path)


def test_write() -> None:
    """Writes keep unknown keys and leave unchanged files untouched."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        original = sample.ORDERS.replace(
            "---\n# Orders", "x-team: {name: sales}\n---\n# Orders"
        )
        sample.plant(root, {"sales/orders.md": original})
        shelf = bundle.Bundle(root)
        concept = shelf.read("sales/orders")
        file = shelf.write(concept)
        assert file.read_text(encoding="utf-8") == original
        shelf.write(dataclasses.replace(concept, title="All orders"))
        text = file.read_text(encoding="utf-8")
        assert text == original.replace("title: Orders", "title: All orders")
        fresh = values.Concept(path="new/deep/term", kind="Reference")
        assert shelf.write(fresh).is_file()


def test_publish() -> None:
    """Publishing writes concepts and an index in every folder."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        sample.plant(root, {"index.md": sample.ROOT + "Old text.\n"})
        shelf = bundle.Bundle(root)
        orders = dataclasses.replace(
            term("sales/orders", "Orders [all]"),
            description="One row\nper order.",
        )
        shelf.publish([orders, term("sales/eu/vat", "")])
        home = (root / "index.md").read_text(encoding="utf-8")
        sales = (root / "sales/index.md").read_text(encoding="utf-8")
        europe = (root / "sales/eu/index.md").read_text(encoding="utf-8")
        problems = validation.validate(root)
    assert home == sample.ROOT.replace(
        "# Acme\n", "# Acme\n\n- [sales/](sales/index.md)\n"
    )
    assert sales == (
        "# sales\n\n- [Orders \\[all\\]](orders.md): One row per order.\n"
        "- [eu/](eu/index.md)\n"
    )
    assert europe == "# eu\n\n- [vat](vat.md)\n"
    assert not problems


def test_root() -> None:
    """A new root index gets okf_version and the folder's name."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder) / "acme"
        bundle.Bundle(root).publish([term("pat", "PAT")])
        home = (root / "index.md").read_text(encoding="utf-8")
        assert not validation.validate(root)
        (root / "index.md").write_text("---\n- x\n---\n", encoding="utf-8")
        bundle.Bundle(root).catalog([])
        broken = (root / "index.md").read_text(encoding="utf-8")
    assert home == (
        '---\nokf_version: "0.3"\ntitle: acme\n---\n\n# acme\n\n'
        "- [PAT](pat.md)\n"
    )
    assert broken == "---\n- x\n---\n\n# acme\n\n"


def test_record() -> None:
    """Records go to log.md under their date, newest first."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        shelf = bundle.Bundle(root)
        shelf.record("First.", datetime.date(2026, 11, 1))
        shelf.record("Second.", datetime.date(2026, 12, 1))
        text = (root / "log.md").read_text(encoding="utf-8")
    assert text == (
        "# Log\n\n## 2026-12-01\n\n- Second.\n\n## 2026-11-01\n\n- First.\n"
    )


def term(path: str, title: str) -> values.Concept:
    """Builds a minimal concept for publishing.

    Args:
        path: The concept ID.
        title: The title, possibly empty.

    Returns:
        The concept.
    """
    return values.Concept(path=path, kind="Reference", title=title)

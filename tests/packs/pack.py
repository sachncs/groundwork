# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: both shipped packs load, and every broken piece is refused."""

import pathlib
import shutil
import tempfile

import pytest
import yaml

from groundwork.core import errors
from groundwork.packs import pack

PACKS = pathlib.Path(__file__).resolve().parents[2] / "packs"
STATEMENT = "documents/statement"
METRIC = """\
---
type: Attested Computation
title: Broken
runtime: bigquery
parameters:
  - {name: end, type: date, required: true}
computation: pat.sql
attester: {resource: pat.attest.sql}
---
"""

# Each break is a path in a copy of the finance pack and its new
# text, or None to delete it.
BREAKS = (
    ("pack.yaml", None),
    ("sensitivity.yaml", None),
    ("extra.txt", "unknown piece"),
    ("pack.yaml", "name: finance\n"),
    ("pack.yaml", "name: other\nversion: 1\n"),
    ("pack.yaml", "name: finance\nversion: 1\nowner: x\n"),
    ("pack.yaml", "name: [finance\n"),
    ("pack.yaml", "- a list\n"),
    ("pack.yaml", "name: finance\nversion: 1\nsources: bigquery\n"),
    ("glossary/pat.md", "no frontmatter\n"),
    ("glossary/pat.md", "---\ntype: Reference\n"),
    ("glossary/pat.md", "---\ntitle: PAT\n---\n"),
    ("glossary/pat.md", "---\ntype: [Reference\n---\n"),
    ("glossary/two_words.md", "---\ntype: Reference\ntitle: x\n---\n"),
    (f"{STATEMENT}/locate.yaml", None),
    (f"{STATEMENT}/notes.txt", "unknown"),
    (f"{STATEMENT}/schema.json", "{not json"),
    (f"{STATEMENT}/schema.json", "[]"),
    (f"{STATEMENT}/checks.sql", "-- only a comment\n"),
    ("documents/loose.yaml", "a: 1\n"),
    ("metrics/pat.attest.sql", None),
    ("metrics/notes.txt", "unknown"),
    ("metrics/two_words.sql", "SELECT 1"),
    ("metrics/pat.sql", "SELECT @entities, @extra"),
    ("metrics/pat.attest.sql", "SELECT @undeclared"),
    ("metrics/pat.md", "---\ntype: Reference\ntitle: x\n---\n"),
    ("metrics/pat.md", METRIC.replace("runtime: bigquery\n", "")),
    ("metrics/pat.md", METRIC.replace("pat.sql", "other.sql")),
    ("metrics/pat.md", METRIC.replace("pat.attest.sql", "x.sql")),
    ("metrics/pat.md", METRIC.replace("- {name: end", "- {name: two_words")),
    ("metrics/pat.md", METRIC.replace("type: date, ", "")),
    ("metrics/pat.md", METRIC.replace("parameters:\n", "parameters: 1\n")),
    ("evaluation/mutations.yaml", None),
    ("evaluation/judges.yaml", "judges: {}\n"),
    ("evaluation/judges.yaml", "judges:\n  - tags: [pat]\n"),
    ("evaluation/judges.yaml", "other:\n  - name: numeric\n"),
)

POLICY = "{name: open, table: ledger.facts, filter: 'TRUE', readers: all}"
# Each is a sensitivity.yaml the loader must refuse.
RULES = (
    "- a list\n",
    "columns: [pan]\nowners: [x]\n",
    "columns: pan\n",
    "columns: ['']\n",
    "patterns: {name: pan}\n",
    "patterns: [{name: pan}]\n",
    "patterns: [{name: pan, regex: x, flags: i}]\n",
    "patterns: [{name: two_words, regex: x}]\n",
    "patterns: [{name: pan, regex: '[A-Z'}]\n",
    "patterns: [{name: pan, regex: '[0-9]*'}]\n",
    "patterns: [{name: pan, regex: 7}]\n",
    "restricted: [ledger.facts rows]\n",
    "restricted: [{asset: '*.facts'}]\n",
    "restricted: [{asset: '', reason: x}]\n",
    "policies: [{name: open, table: ledger.facts, filter: 'TRUE'}]\n",
    "policies: [{name: Open, table: ledger.facts, filter: x, readers: a}]\n",
    "policies: [{name: a, table: ledger.facts, filter: x, readers: 'b c'}]\n",
    "policies: [{name: a, table: facts, filter: x, readers: b}]\n",
    "policies: [{name: a, table: ledger.facts, filter: 'x; y', readers: b}]\n",
    f"policies: [{POLICY}, {POLICY}]\n",
)


def copy(folder: pathlib.Path) -> pathlib.Path:
    """Copies the finance pack into a scratch folder.

    Args:
        folder: The scratch folder.

    Returns:
        The copied pack's folder.
    """
    target = folder / "finance"
    shutil.copytree(PACKS / "finance", target)
    return target


def test_finance() -> None:
    """The finance pack loads with typed views of every piece."""
    loaded = pack.Pack.load(PACKS / "finance")
    assert loaded.name == "finance"
    assert [path.stem for path in loaded.glossary] == ["owners", "pat", "pbt"]
    statement = loaded.documents["statement"]
    assert statement.cues["minimum"] == 2
    assert "units" in statement.rules
    assert "ASSERT" in statement.checks
    assert statement.schema["required"] == ["figures"]
    assert sorted(loaded.metrics) == ["pat", "pbt"]
    pat = loaded.metrics["pat"]
    names = [parameter.name for parameter in pat.parameters]
    assert names == ["entities", "end", "span", "basis", "currency"]
    assert all(parameter.required for parameter in pat.parameters)
    assert pat.runtime == "bigquery"
    assert "ledger.entities" in pat.attester
    judges = [judge["name"] for judge in loaded.evaluation.judges]
    assert "number" in judges
    assert loaded.evaluation.adversaries and loaded.evaluation.mutations
    rules = loaded.sensitivity
    assert "pan" in rules.columns
    assert [entry.name for entry in rules.patterns] == [
        "pan",
        "aadhaar",
        "account",
    ]
    assert rules.restricted[0].asset == "*.ledger.facts"
    assert [entry.readers for entry in rules.policies] == [
        "analysts",
        "auditors",
    ]
    assert "WHERE published" in rules.policies[0].filter
    assert loaded.taxonomies == ("indas", "ifrs")


def test_retail() -> None:
    """A pack with no documents loads: the loader is industry-free."""
    loaded = pack.Pack.load(str(PACKS / "retail"))
    assert loaded.documents == {}
    assert list(loaded.metrics) == ["revenue"]
    assert loaded.metrics["revenue"].computation.startswith("-- Copyright")


def test_optional() -> None:
    """Hidden files are ignored and metrics may be absent."""
    with tempfile.TemporaryDirectory() as scratch:
        root = copy(pathlib.Path(scratch))
        shutil.rmtree(root / "metrics")
        (root / ".hidden").write_text("ignored", encoding="utf-8")
        assert pack.Pack.load(root).metrics == {}


@pytest.mark.parametrize("path,text", BREAKS)
def test_broken(path: str, text: str | None) -> None:
    """Each missing, unknown or malformed piece raises Invalid.

    Args:
        path: The piece to break, relative to the pack.
        text: Its new text, or None to delete it.
    """
    with tempfile.TemporaryDirectory() as scratch:
        root = copy(pathlib.Path(scratch))
        target = root / path
        if text is None:
            target.unlink()
        else:
            target.write_text(text, encoding="utf-8")
        with pytest.raises(errors.Invalid):
            pack.Pack.load(root)


def test_shapes() -> None:
    """Folders that should be files, and the reverse, are refused."""
    swaps = ("glossary", "documents", "metrics", "evaluation")
    for name in swaps:
        with tempfile.TemporaryDirectory() as scratch:
            root = copy(pathlib.Path(scratch))
            shutil.rmtree(root / name)
            (root / name).write_text("not a folder", encoding="utf-8")
            with pytest.raises(errors.Invalid):
                pack.Pack.load(root)
    with tempfile.TemporaryDirectory() as scratch:
        root = copy(pathlib.Path(scratch))
        for concept in (root / "glossary").iterdir():
            concept.unlink()
        with pytest.raises(errors.Invalid):
            pack.Pack.load(root)
        with pytest.raises(errors.Invalid):
            pack.Pack.load(root / "pack.yaml")


@pytest.mark.parametrize("text", RULES)
def test_rules(text: str) -> None:
    """Each malformed sensitivity rule raises Invalid on load.

    Args:
        text: The broken sensitivity.yaml.
    """
    with tempfile.TemporaryDirectory() as scratch:
        root = copy(pathlib.Path(scratch))
        (root / "sensitivity.yaml").write_text(text, encoding="utf-8")
        with pytest.raises(errors.Invalid):
            pack.Pack.load(root)


def test_bare() -> None:
    """A sensitivity file may leave every list out."""
    assert pack.sensitivity({}) == pack.Sensitivity()
    found = pack.sensitivity({"policies": [yaml.safe_load(POLICY)]})
    assert found.policies == (
        pack.Policy("open", "ledger.facts", "TRUE", "all"),
    )

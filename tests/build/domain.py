# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: a build publishes the packs' concepts and applies their rules."""

import dataclasses
import json
import pathlib
import shutil
import tempfile
from collections.abc import Sequence

import pytest

from groundwork.build import builder
from groundwork.build import domain
from groundwork.build import drafts
from groundwork.build import joins
from groundwork.bundle import bundle
from groundwork.bundle import trust
from groundwork.bundle import validation
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.packs import pack
from groundwork.packs import redaction
from tests.build import builder as cases
from tests.build import fakes

PACKS = pathlib.Path(__file__).resolve().parents[2] / "packs"
FINANCE = pack.Pack.load(PACKS / "finance")
PUBLISHED = (
    "glossary/owners",
    "glossary/pat",
    "glossary/pbt",
    "metrics/pat",
    "metrics/pbt",
)
VERIFIED = "verified:\n  - {by: human:ana, at: 2026-11-02T00:00:00Z}\n"


def make(
    root: pathlib.Path,
    sources: Sequence[seams.Source] = (),
    packs: Sequence[pack.Pack] = (FINANCE,),
    scribe: seams.Writer | None = None,
    steps: dict[str, builder.Steps] | None = None,
) -> builder.Builder:
    """Builds a builder over a temp bundle, with packs on its drafter.

    Args:
        root: The bundle folder.
        sources: The sources.
        packs: The loaded packs.
        scribe: The writer; a fresh Scribe when not given.
        steps: The optional steps of each source.

    Returns:
        The builder.
    """
    drafter = drafts.Drafter(
        scribe or fakes.Scribe(), "groundwork", fakes.clock, packs
    )
    return builder.Builder(
        sources,
        drafter,
        joins.Joiner,
        bundle.Bundle(root),
        validation.validate,
        steps,
    )


def reviewed(text: str) -> str:
    """Adds a person's verification to a concept file's frontmatter.

    Args:
        text: The concept file.

    Returns:
        The file, verified by human:ana.
    """
    head, fence, body = text.partition("\n---\n")
    return head + "\n" + VERIFIED.rstrip("\n") + fence + body


def plant(root: pathlib.Path, name: str, text: str) -> pathlib.Path:
    """Writes a file into the bundle.

    Args:
        root: The bundle folder.
        name: The bundle-relative file name.
        text: The file text.

    Returns:
        The file.
    """
    file = root / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return file


def test_rules() -> None:
    """Every pack's column patterns are collected once, lower-cased."""
    other = dataclasses.replace(
        FINANCE,
        name="retail",
        sensitivity=pack.Sensitivity(columns=("PAN", "*_card")),
    )
    assert domain.rules([FINANCE, other]) == (
        "pan",
        "account",
        "ifsc",
        "aadhaar",
        "salary",
        "*_card",
    )
    assert not domain.rules([])
    bare = dataclasses.replace(FINANCE, sensitivity=pack.Sensitivity())
    assert not domain.rules([bare])


@pytest.mark.parametrize("listed", ["pan", [""], [3]])
def test_malformed(listed: object) -> None:
    """A sensitivity list that is not text is refused on load.

    Args:
        listed: The malformed "columns" value.
    """
    with pytest.raises(errors.Invalid, match="columns|column"):
        pack.sensitivity({"columns": listed})


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("acme.ledger.facts", True),
        ("ACME.Ledger.Facts", True),
        ("acme.ledger.entities", False),
        ("acme.sales.facts", False),
    ],
)
def test_globs(name: str, expected: bool) -> None:
    """A pack's restricted glob marks matching assets restricted.

    Args:
        name: The asset's name.
        expected: Whether it is restricted after marking.
    """
    assert domain.globs([FINANCE, FINANCE]) == ("*.ledger.facts",)
    asset = values.Asset(source="warehouse", name=name, kind="table")
    drafter = drafts.Drafter(fakes.Scribe(), "groundwork", packs=[FINANCE])
    assert drafter.mark(asset).restricted is expected
    held = dataclasses.replace(asset, restricted=True)
    assert domain.restrict(held, ()) is held


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("pan", True),
        ("PAN", True),
        ("customer_pan", True),
        ("payer.pan", True),
        ("pan-number", True),
        ("bank_account", True),
        ("gross_card", True),
        ("company", False),
        ("panel", False),
        ("accounts", False),
        ("amount", False),
    ],
)
def test_sensitive(name: str, expected: bool) -> None:
    """A pattern matches the whole name, its leaf, or one of its words.

    Args:
        name: The column name.
        expected: Whether it is sensitive.
    """
    assert domain.sensitive(name, ("pan", "account", "*_card")) is expected


def test_mark() -> None:
    """Matching columns are marked; tagged ones stay; none unmarked."""
    asset = values.Asset(
        source="warehouse",
        name="acme.people",
        kind="table",
        columns=(
            fakes.column("pan", "STRING"),
            fakes.column("email", "STRING", sensitive=True),
            fakes.column("id"),
        ),
    )
    marked = domain.mark(asset, ("pan",))
    assert [column.sensitive for column in marked.columns] == [
        True,
        True,
        False,
    ]
    assert domain.mark(asset, ()) is asset
    assert domain.mark(marked, ("pan",)) is marked


def test_entries() -> None:
    """A pack publishes its glossary, then its metrics and their SQL."""
    found = domain.entries(FINANCE)
    assert tuple(entry.path for entry in found) == PUBLISHED
    assert {entry.pack for entry in found} == {"finance"}
    assert not found[0].files
    metric = found[-1]
    assert metric.text == (PACKS / "finance/metrics/pbt.md").read_text(
        encoding="utf-8"
    )
    assert dict(metric.files) == {
        ".sql": FINANCE.metrics["pbt"].computation,
        ".attest.sql": FINANCE.metrics["pbt"].attester,
    }


def test_publish() -> None:
    """The packs' concepts land verbatim, with their own fields."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        report = make(root, [fakes.Warehouse(fakes.sales())]).build()
        assert report.clean(), report
        assert report.written[-5:] == PUBLISHED
        assert report.metrics == 0
        for path in PUBLISHED:
            source = PACKS / "finance" / (path + ".md")
            assert (root / (path + ".md")).read_bytes() == source.read_bytes()
        for suffix in (".sql", ".attest.sql"):
            copied = (root / "metrics" / ("pat" + suffix)).read_text()
            assert (
                copied
                == (PACKS / "finance/metrics" / ("pat" + suffix)).read_text()
            )
        concept = bundle.Bundle(root).read("glossary/pat")
        assert concept.generated is None and not concept.verified
        assert "(pat.md)" in (root / "glossary" / "index.md").read_text()
        again = make(root, [fakes.Warehouse(fakes.sales())]).build()
        assert again.written[-5:] == PUBLISHED and not again.proposals


def test_kept() -> None:
    """A person's copy is never overwritten; a change is proposed."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        pat = (PACKS / "finance/glossary/pat.md").read_text(encoding="utf-8")
        edited = reviewed(pat.replace("PAT is the profit", "PAT, the profit"))
        glossary = plant(root, "glossary/pat.md", edited)
        metric = (PACKS / "finance/metrics/pat.md").read_text(encoding="utf-8")
        plant(root, "metrics/pat.md", reviewed(metric))
        sql = plant(root, "metrics/pat.sql", "SELECT 1\n")
        report = make(root).build()
        assert report.clean(), report
        assert glossary.read_text(encoding="utf-8") == edited
        assert sql.read_text(encoding="utf-8") == "SELECT 1\n"
        assert report.kept == ("glossary/pat", "metrics/pat")
        assert "glossary/pat" not in report.written
        (proposal,) = report.proposals
        assert proposal.path == "glossary/pat"
        assert "-**PAT, the profit" in proposal.diff
        assert "+**PAT is the profit" in proposal.diff
        shelf = bundle.Bundle(root)
        assert trust.tier(shelf.read("glossary/pat")) is values.Tier.HUMAN


def test_machine() -> None:
    """A copy no person reviewed is replaced by the pack's text."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        file = plant(
            root,
            "glossary/pat.md",
            "---\ntype: Reference\ntitle: PAT\n"
            "generated: {by: groundwork/gemini-x, at: 2026-11-01T00:00:00Z}\n"
            "---\n# PAT\n",
        )
        report = make(root).build()
        assert "glossary/pat" in report.written and not report.kept
        assert (
            file.read_bytes()
            == (PACKS / "finance/glossary/pat.md").read_bytes()
        )


def test_repeats() -> None:
    """A concept two packs publish is written once, for the first."""
    with tempfile.TemporaryDirectory() as folder:
        twin = pathlib.Path(folder) / "twin" / "finance"
        shutil.copytree(PACKS / "finance", twin)
        root = pathlib.Path(folder) / "bundle"
        report = make(root, packs=[FINANCE, pack.Pack.load(twin)]).build()
        assert report.written == PUBLISHED
        assert [failure.asset for failure in report.failures] == list(
            PUBLISHED
        )
        assert {failure.step for failure in report.failures} == {"packs"}
        assert {failure.message for failure in report.failures} == {"repeats"}


def test_unreadable() -> None:
    """A pack whose files vanished after loading is a failure."""
    with tempfile.TemporaryDirectory() as folder:
        copied = pathlib.Path(folder) / "packs" / "finance"
        shutil.copytree(PACKS / "finance", copied)
        loaded = pack.Pack.load(copied)
        (copied / "glossary" / "pat.md").unlink()
        root = pathlib.Path(folder) / "bundle"
        report = make(root, packs=[loaded]).build()
        (failure,) = report.failures
        assert (failure.source, failure.step) == ("finance", "packs")
        assert not report.written


def test_unwritable() -> None:
    """A pack concept the bundle cannot hold is a failure."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        plant(root, "glossary", "a file where a folder should be")
        report = make(root).build()
        assert {failure.asset for failure in report.failures} == set(
            PUBLISHED[:3]
        )
        assert report.written == PUBLISHED[3:]


def test_drafts() -> None:
    """Columns a pack names stay out of prompts and joins.

    The source tags none of them, yet the draft leaves out the
    description of pan, the schema marks it, a join on account is
    never sampled, and the binding keeps the source's fingerprint.
    """
    holders = values.Asset(
        source="warehouse",
        name="acme.bank.accounts",
        kind="table",
        columns=(
            fakes.column("account", "STRING", key=True),
            fakes.column("pan", "STRING"),
        ),
    )
    payments = values.Asset(
        source="warehouse",
        name="acme.bank.payments",
        kind="table",
        columns=(fakes.column("id"), fakes.column("account", "STRING")),
    )
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        scribe = fakes.Scribe()
        source = fakes.Warehouse([holders, payments])
        report = make(root, [source], scribe=scribe).build()
        assert report.clean(), report
        (prompt,) = [text for text in scribe.prompts if "accounts" in text]
        assert "- pan (STRING, sensitive)\n" in prompt
        assert "Declared pan." not in prompt
        (rejected,) = report.rejected
        assert rejected.reason == "a sensitive column is never sampled"
        assert not source.calls
        concept = bundle.Bundle(root).read("bigquery/acme/bank/accounts")
        assert "| `pan` | STRING | sensitive | The pan column. |" in (
            concept.body
        )
        assert concept.binding is not None
        assert concept.binding.fingerprint == source.fingerprint(holders)


PAN = "ABCDE1234F"


def test_redacted() -> None:
    """A PAN-like string reaches neither the writer nor the bundle.

    The writer is wrapped as the command line wraps it, and the
    drafter redacts what it writes, even text the writer returns.
    """
    holders = values.Asset(
        source="warehouse",
        name="acme.bank.holders",
        kind="table",
        description=f"Holders, such as {PAN}.",
        columns=(values.Column("id", "INT64", description=f"Like {PAN}."),),
    )
    scribe = fakes.Scribe()
    redactor = redaction.Redactor.gather([FINANCE])
    echo = cases.Fixed(
        json.dumps({"description": f"Owner {PAN}.", "tags": [PAN]})
    )
    for writer in (redaction.Writer(scribe, redactor), echo):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            source = fakes.Warehouse([holders])
            make(root, [source], scribe=writer).build()
            texts = [
                file.read_text(encoding="utf-8") for file in root.rglob("*.md")
            ]
            assert not any(PAN in text for text in texts)
            assert any("[redacted:pan]" in text for text in texts)
    assert scribe.prompts and not any(PAN in text for text in scribe.prompts)
    assert any("[redacted:pan]" in text for text in scribe.prompts)


def test_metric() -> None:
    """A history metric named like a pack metric yields to the pack."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        source = fakes.Warehouse([])
        reply = cases.Fixed('{"name": "pat", "description": "Sum."}')
        steps = {"warehouse": builder.Steps(builder.History(cases.statements))}
        report = make(root, [source], scribe=reply, steps=steps).build()
        assert report.written == PUBLISHED
        assert report.metrics == 0
        assert {failure.message for failure in report.failures} == {
            "metrics/pat repeats"
        }
        assert (root / "metrics" / "pat.md").read_bytes() == (
            PACKS / "finance/metrics/pat.md"
        ).read_bytes()

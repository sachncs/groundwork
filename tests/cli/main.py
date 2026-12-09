# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: every command, its arguments and its exit codes."""

import dataclasses
import datetime
import json
import pathlib
import tempfile
import time
from collections.abc import Iterator, Sequence
from typing import Any

import pytest
import starlette.applications

from groundwork.cli import evidence
from groundwork.cli import main
from groundwork.cli import wiring
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.documents import assertions
from groundwork.documents import ledger
from groundwork.evaluation import report
from groundwork.evaluation.arms import agent
from groundwork.release import archive
from groundwork.server import budget
from groundwork.server import oauth
from groundwork.settings import config
from tests.build import fakes as building
from tests.cli import fakes
from tests.cli import smoke as smoking
from tests.documents import fakes as documents
from tests.documents import pipeline as statements
from tests.evaluation import agents as selling
from tests.evaluation import bridge
from tests.evaluation.bridge import solving as solved
from tests.server import fakes as serving
from tests.watch import fakes as watching

REFUSED = values.Answer(text="Not available from these sources.", refused=True)
STAMP = "20261201T000000Z"


@pytest.fixture(name="folder")
def fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[pathlib.Path]:
    """Runs each test in an empty folder of its own.

    Args:
        monkeypatch: Changes the working directory.

    Yields:
        The folder.
    """
    with tempfile.TemporaryDirectory() as name:
        monkeypatch.chdir(name)
        yield pathlib.Path(name)


def run(
    folder: pathlib.Path, *argv: str, parts: wiring.Overrides | None = None
) -> int:
    """Runs one command against the folder's configuration.

    Args:
        folder: The folder holding groundwork.yaml.
        *argv: The command and its arguments.
        parts: The overrides.

    Returns:
        The exit code.
    """
    file = str(folder / "groundwork.yaml")
    return main.main([*argv, "--config", file], parts or wiring.Overrides())


def guarded(source: fakes.Source) -> wiring.Overrides:
    """Supplies one source and a stand-in identity.

    Args:
        source: The source.

    Returns:
        The overrides.
    """
    return wiring.Overrides(sources={"warehouse": source}, identity="me")


def test_commands() -> None:
    """Every command is one word, with its options."""
    top = main.parser()
    parsed = top.parse_args(["evaluate", "--plan", "p", "--split", "dev"])
    assert (parsed.command, parsed.plan, parsed.split) == (
        "evaluate",
        "p",
        "dev",
    )
    assert top.parse_args(["watch", "ledger"]).target == "ledger"
    assert top.parse_args(["deploy", "r", "--dry"]).dry
    assert top.parse_args(["build"]).config == "groundwork.yaml"
    assert set(main.COMMANDS) == {name for name, _ in main.HELP}


def test_usage(capsys: pytest.CaptureFixture[str]) -> None:
    """Misuse exits with 2, help with 0.

    Args:
        capsys: Captures the output.
    """
    assert main.main(["bogus"]) == 2
    assert main.main([]) == 2
    assert main.main(["deploy", "r", "--apply", "--dry"]) == 2
    assert main.main(["evaluate", "--split", "neither"]) == 2
    assert main.main(["verify", "glossary/pat"]) == 2
    assert main.main(["--help"]) == 0
    assert "Traceback" not in capsys.readouterr().err


def test_config(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing or invalid configuration is a clean exit 2.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    assert run(folder, "build") == 2
    (folder / "groundwork.yaml").write_text("version: [", "utf-8")
    assert run(folder, "build") == 2
    message = capsys.readouterr().err
    assert message.startswith("groundwork: ")
    assert "Traceback" not in message


def test_errors(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Other Groundwork errors exit with 1 and one line.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder)
    broken = fakes.Source()
    broken.broken = errors.Denial("no")
    assert run(folder, "watch", parts=guarded(broken)) == 1
    assert capsys.readouterr().err == "groundwork: no\n"


def test_init(folder: pathlib.Path) -> None:
    """The init command writes the file, then never overwrites it.

    Args:
        folder: The test's folder.
    """
    assert run(folder, "init") == 0
    assert config.load(folder / "groundwork.yaml").version == "0.5"
    assert run(folder, "init") == 2


def test_preflight(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A readable source that refuses writes passes preflight.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder)
    source = fakes.Source()
    assert run(folder, "preflight", parts=guarded(source)) == 0
    printed = capsys.readouterr().out
    assert "1 assets, about 1 writer calls" in printed
    assert "read granted on acme.sales.orders" in printed
    assert "write refused" in printed
    assert source.statements == ["DELETE FROM `acme.sales.orders` WHERE FALSE"]


@pytest.mark.parametrize(
    "readable,writable,assets",
    [(False, False, True), (True, True, True), (True, False, False)],
)
def test_unready(
    folder: pathlib.Path, readable: bool, writable: bool, assets: bool
) -> None:
    """No read, an unrefused write or no assets fails preflight.

    Args:
        folder: The test's folder.
        readable: Whether the source grants reads.
        writable: Whether the source lets a write through.
        assets: Whether the source holds any asset.
    """
    fakes.settings(folder)
    source = fakes.Source(
        assets=(fakes.ASSET,) if assets else (),
        readable=readable,
        guarded=not writable,
    )
    assert run(folder, "preflight", parts=guarded(source)) == 1


def test_survey(folder: pathlib.Path) -> None:
    """A failed survey fails preflight; an unknown name is misuse.

    Args:
        folder: The test's folder.
    """
    fakes.settings(folder)
    source = fakes.Source()
    source.broken = errors.Denial("no")
    assert run(folder, "preflight", parts=guarded(source)) == 1
    unknown = ("preflight", "--source", "x")
    assert run(folder, *unknown, parts=guarded(source)) == 2


def drafting(broken: Sequence[str] = ()) -> wiring.Overrides:
    """Supplies the sales warehouse and a scripted writer.

    Args:
        broken: Assets whose drafts fail.

    Returns:
        The overrides.
    """
    source = building.Warehouse(building.sales())
    return wiring.Overrides(
        sources={"warehouse": source},
        writer=building.Scribe(broken),
        clock=building.clock,
    )


def test_build(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A clean build exits 0, and verify records a person's review.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder)
    assert run(folder, "build", parts=drafting()) == 0
    assert "wrote 2 concepts" in capsys.readouterr().out
    path = "bigquery/acme/sales/orders"
    assert (folder / "bundle" / f"{path}.md").is_file()
    assert run(folder, "verify", path, "--reviewer", "ana") == 0
    assert f"verified {path} as human:ana" in capsys.readouterr().out
    robot = "bot@acme.iam.gserviceaccount.com"
    assert run(folder, "verify", path, "--reviewer", robot) == 2


PAN = "ABCDE1234F"


def test_redacted(folder: pathlib.Path) -> None:
    """A PAN-like string reaches neither the writer nor the bundle.

    The finance pack's pan pattern redacts every prompt the command's
    writer is sent, and the text of every concept the build writes.

    Args:
        folder: The test's folder.
    """
    fakes.settings(folder, packs=["finance"])
    holders = values.Asset(
        source="warehouse",
        name="acme.bank.holders",
        kind="table",
        description=f"Account holders, such as {PAN}.",
        columns=(values.Column("id", "INT64", description=f"e.g. {PAN}"),),
    )
    scribe = building.Scribe()
    parts = wiring.Overrides(
        sources={"warehouse": building.Warehouse([holders])},
        writer=scribe,
        clock=building.clock,
        packs=fakes.ROOT / "packs",
    )
    assert run(folder, "build", parts=parts) == 0
    assert scribe.prompts
    assert not any(PAN in prompt for prompt in scribe.prompts)
    assert "[redacted:pan]" in scribe.prompts[0]
    written = (folder / "bundle" / "bigquery/acme/bank/holders.md").read_text(
        encoding="utf-8"
    )
    assert PAN not in written and "[redacted:pan]" in written


def test_failed(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failed draft fails the build and is listed.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder)
    assert run(folder, "build", parts=drafting(["acme.sales.orders"])) == 1
    assert "failed: warehouse acme.sales.orders" in capsys.readouterr().out


def test_watch(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A watched source is named once, as argument or option.

    Without watch.remote the edits stay in the local bundle.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder)
    parts = wiring.Overrides(
        sources={"warehouse": fakes.Source()}, clock=building.clock
    )
    assert run(folder, "watch", parts=parts) == 0
    printed = capsys.readouterr().out
    assert "changes" in printed and "set watch.remote" in printed
    assert (folder / "bundle" / "log.md").is_file()
    assert run(folder, "watch", "warehouse", parts=parts) == 0
    assert run(folder, "watch", "--source", "warehouse", parts=parts) == 0
    both = ("watch", "warehouse", "--source", "other")
    assert run(folder, *both, parts=parts) == 2
    assert run(folder, "watch", "missing", parts=parts) == 2


def test_publish(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With watch.remote, a clone is reconciled and pushed on a branch.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    remote = "https://git.example.com/acme/bundle.git"
    fakes.settings(folder, watch={"remote": remote})
    git = fakes.Git()
    source = fakes.Source(assets=())
    source.assets = [fakes.ASSET]
    parts = wiring.Overrides(
        sources={"warehouse": source}, clock=building.clock, git=git
    )
    assert run(folder, "watch", parts=parts) == 0
    clone = git.commands[0]
    assert clone[:4] == ["git", "clone", "--quiet", "--"]
    assert clone[4] == remote
    root = clone[5]
    branch = "refs/heads/watch-2026-12-01"
    assert git.commands[-1] == [
        "git",
        "-C",
        root,
        "push",
        remote,
        f"{branch}:{branch}",
    ]
    printed = capsys.readouterr().out
    assert f"pushed branch watch-2026-12-01 at {fakes.SHA}" in printed
    assert "open a pull request" in printed
    assert not (folder / "bundle").exists()


def test_quiet(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A reconcile that finds nothing pushes no branch.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder, watch={"remote": "origin"})
    git = fakes.Git()
    parts = wiring.Overrides(sources={}, clock=building.clock, git=git)
    assert run(folder, "watch", parts=parts) == 0
    assert [command[1] for command in git.commands] == ["clone"]
    assert "no branch was pushed" in capsys.readouterr().out


def test_asset(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With --asset, watch reconciles only that asset.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder)
    parts = wiring.Overrides(
        sources={"warehouse": fakes.Source()}, clock=building.clock
    )
    assert run(folder, "watch", "--asset", fakes.ASSET.name, parts=parts) == 0
    assert "changes" in capsys.readouterr().out
    log = (folder / "bundle" / "log.md").read_text(encoding="utf-8")
    assert f"Reconciled asset {fakes.ASSET.name}" in log
    state = json.loads(
        (folder / "bundle" / ".groundwork" / "state.json").read_text(
            encoding="utf-8"
        )
    )
    assert list(state["triggered"]) == [fakes.ASSET.name]
    assert "sources" not in state
    both = ("watch", "warehouse", "--asset", fakes.ASSET.name)
    assert run(folder, *both, parts=parts) == 2


def test_drift(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The job reconciles each drifted asset once, then every source.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder, watch={"remote": "origin"}, deploy=fakes.DEPLOY)
    hour = datetime.timedelta(hours=1)
    logbook = watching.Logbook(
        watching.line("acme.sales.refunds", building.NOW - hour),
        watching.line(fakes.ASSET.name, building.NOW - hour),
        watching.line(fakes.ASSET.name, building.NOW - 2 * hour),
    )
    git = fakes.Git()
    parts = wiring.Overrides(
        sources={"warehouse": fakes.Source()},
        clock=building.clock,
        git=git,
        drift=logbook,
        identity="worker",
    )
    assert run(folder, "watch", parts=parts) == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed[:2] == [
        f"drift: reconciling {fakes.ASSET.name}",
        "drift: reconciling acme.sales.refunds",
    ]
    assert "changes" in printed[2]
    statement, credentials = logbook.statements[0]
    assert '"groundwork"' in json.loads(statement)["filter"]
    assert credentials == "worker"
    assert run(folder, "watch", "--asset", "x", parts=parts) == 0
    assert len(logbook.statements) == 1


class Reader:
    """An extractor that returns the figures of the test statement.

    Attributes:
        name: The extractor's name.
    """

    name = "reader"

    def extract(
        self, document: values.Document, pages: Any, schema: Any
    ) -> list[values.Figure]:
        """Reads the statement page's figures.

        Args:
            document: The document.
            pages: The located pages.
            schema: The extraction schema.

        Returns:
            The figures as printed on page two.
        """
        del document, pages, schema
        return [
            values.Figure(label, text, 2, statements.HEADING, statements.UNIT)
            for label, text in statements.LINES
        ]


def reading(texts: Sequence[str]) -> wiring.Overrides:
    """Supplies one document, a reader and an in-memory ledger.

    Args:
        texts: The document's page texts.

    Returns:
        The overrides.
    """
    found = wiring.Reading(
        statements.DOCUMENT, tuple(texts), "acme", "standalone", "INR"
    )
    return wiring.Overrides(
        extractor=Reader(),
        book=documents.Memory(),
        documents=lambda name: [found],
        packs=fakes.ROOT / "packs",
    )


def collection(folder: pathlib.Path) -> None:
    """Configures one statements collection over the finance pack.

    Args:
        folder: The test's folder.
    """
    fakes.settings(
        folder,
        packs=["finance"],
        documents={
            "statements": {"bucket": "gs://filings/", "readers": fakes.READERS}
        },
    )


def test_extract(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Checked facts load, held ones fail it, and unlocated pass.

    The sample statement's owners and minority do not add up to PAT,
    so those three facts are held for review.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    collection(folder)
    parts = reading(statements.TEXTS)
    assert run(folder, "extract", parts=parts) == 1
    assert "loaded, 2 loaded, 3 held" in capsys.readouterr().out
    book = parts.book
    assert isinstance(book, documents.Memory)
    granted = [text for text in book.statements if "ROW ACCESS" in text]
    assert len(granted) == 2
    assert 'GRANT TO ("group:analysts@acme.com")' in granted[0]
    assert "WHERE published" in granted[0]
    assert book.statements.index(granted[0]) < book.statements.index(
        ledger.SEEN
    )
    notes = reading(["Notes only"])
    assert run(folder, "extract", "statements", parts=notes) == 0
    assert "unlocated, 0 loaded, 0 held" in capsys.readouterr().out


def test_unread(folder: pathlib.Path) -> None:
    """No currency, a stray PDF or an unknown collection is misuse.

    Args:
        folder: The test's folder.
    """
    collection(folder)
    files = fakes.Bucket({"filings/acme/q3.pdf": fakes.pdf()})
    parts = wiring.Overrides(packs=fakes.ROOT / "packs", files=files)
    assert run(folder, "extract", parts=parts) == 2
    texts = reading(statements.TEXTS)
    assert run(folder, "extract", "other", parts=texts) == 2
    library(folder)
    stray = fakes.Bucket({"filings/statements/q3.pdf": fakes.pdf()})
    assert run(folder, "extract", parts=drawing(stray)) == 2
    library(folder, readers={"analysts": ["group:analysts@acme.com"]})
    assert run(folder, "extract", parts=reading(statements.TEXTS)) == 2


def library(folder: pathlib.Path, **entry: Any) -> None:
    """Configures a gemini statements collection in Cloud Storage.

    Args:
        folder: The test's folder.
        **entry: More keys of the collection.
    """
    fakes.settings(
        folder,
        packs=["finance"],
        documents={
            "statements": {
                "bucket": "gs://filings/statements/",
                "extractor": "gemini",
                "basis": "consolidated",
                "currency": "INR",
                "ocr": "projects/p/locations/eu/processors/ocr",
                "readers": fakes.READERS,
                **entry,
            }
        },
        **({"sources": [XBRL]} if "xbrl" in entry else {}),
    )


XBRL = {
    "name": "filings",
    "kind": "xbrl",
    "entities": ["acme"],
    "elements": {"pbt": "ind-as:ProfitBeforeTax"},
    "agent": "AGENT",
}


def drawing(
    files: fakes.Bucket,
    asked: list[Sequence[int]] | None = None,
    **more: Any,
) -> wiring.Overrides:
    """Supplies only the fakes behind the configured readers.

    Args:
        files: The Cloud Storage client.
        asked: Where the pages sent to OCR are recorded.
        **more: More overrides.

    Returns:
        The overrides: storage, OCR, the model and the ledger; no
        documents and no extractor.
    """
    asked = [] if asked is None else asked

    def recognize(content: bytes, pages: Sequence[int]) -> list[str]:
        """Reads scanned pages as notes.

        Args:
            content: The PDF's bytes.
            pages: The page numbers.

        Returns:
            One note per page.
        """
        assert content.startswith(b"%PDF")
        asked.append(pages)
        return [f"Notes {page}" for page in pages]

    return wiring.Overrides(
        packs=fakes.ROOT / "packs",
        files=files,
        ocr=recognize,
        writer=fakes.writer(),
        book=documents.Memory(),
        **more,
    )


def test_library(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The extract command reads Cloud Storage from configuration alone.

    Each PDF's page text comes from its text layer, the scanned page
    from OCR, and the entity from its folder; the gemini extractor
    reads the same pages, and the pack's checks.sql runs.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    library(folder)
    files = fakes.Bucket(
        {
            "filings/statements/acme/q3.pdf": fakes.pdf(),
            "filings/statements/acme/readme.txt": b"skip me",
            "filings/other/beta/q3.pdf": b"not listed",
        }
    )
    asked: list[Sequence[int]] = []
    parts = drawing(files, asked)
    assert run(folder, "extract", parts=parts) == 0
    printed = capsys.readouterr().out
    uri = "gs://filings/statements/acme/q3.pdf"
    assert f"statements: {uri}: loaded, 3 loaded, 0 held" in printed
    assert files.reads == ["filings/statements/acme/q3.pdf"]
    assert asked == [(2,)]
    book = parts.book
    assert isinstance(book, documents.Memory)
    rows = book.tables["ledger.facts"]
    assert {row["entity"] for row in rows} == {"acme"}
    assert {row["basis"] for row in rows} == {"consolidated"}
    read = book.tables["ledger.documents"][-1]
    assert read["pages"] == {"total": 2, "located": [1]}
    rules = documents.kind()
    audited = [found.query for found in assertions.parse(rules.checks)]
    assert audited and all(query in book.statements for query in audited)


def test_filings(folder: pathlib.Path) -> None:
    """A collection that names an xbrl source checks against it.

    Args:
        folder: The test's folder.
    """
    library(folder, xbrl="filings")
    filer = fakes.Filer()
    files = fakes.Bucket({"filings/statements/acme/q3.pdf": fakes.pdf()})
    parts = drawing(files, sources={"filings": filer})
    assert run(folder, "extract", "statements", parts=parts) == 0
    assert filer.asked == ["acme"]
    other = drawing(files, sources={"filings": fakes.Source()})
    assert run(folder, "extract", parts=other) == 2


def test_serve(folder: pathlib.Path) -> None:
    """The serve command builds the app and hands it to a server.

    Args:
        folder: The test's folder.
    """
    fakes.settings(folder)
    serving.catalog(folder / "bundle")
    apps: list[Any] = []
    parts = wiring.Overrides(
        sources={"logs": serving.Logbook()},
        credentials=serving.Issuer(),
        environ=fakes.ENVIRON,
        serve=apps.append,
    )
    assert run(folder, "serve", parts=parts) == 0
    assert isinstance(apps[0], starlette.applications.Starlette)


def test_spending(
    folder: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Serve counts bytes with the meter it is given, or chooses one.

    Args:
        folder: The test's folder.
        monkeypatch: Replaces the Firestore meter's factory.
    """
    fakes.settings(folder, access={"mode": "user"})
    serving.catalog(folder / "bundle")
    asked: list[str] = []

    def counter(name: str, project: str | None = None) -> Any:
        """Records the collection serve would count in.

        Args:
            name: The collection's name.
            project: The project.

        Returns:
            An in-memory meter.
        """
        del project  # Unused: no deploy block is configured.
        asked.append(name)
        return budget.Memory()

    monkeypatch.setattr(budget, "collection", counter)
    identity = oauth.Config(
        url="http://localhost:8080", secret="s" * 32, client="client"
    )
    apps: list[Any] = []
    parts = wiring.Overrides(
        sources={},
        credentials=serving.Issuer(),
        environ={},
        serve=apps.append,
        authority=oauth.Authority(identity, None, None, time.time),
    )
    assert run(folder, "serve", parts=parts) == 0
    assert asked == ["spending"]
    given = dataclasses.replace(parts, meter=budget.Memory())
    assert run(folder, "serve", parts=given) == 0
    assert asked == ["spending"] and len(apps) == 2


def test_stdio(folder: pathlib.Path) -> None:
    """Only streamable HTTP is served; stdio fails as the file loads.

    Args:
        folder: The test's folder.
    """
    server = {"url": "http://localhost", "secret": "SIGNING"}
    fakes.settings(folder, server={**server, "transport": "stdio"})
    parts = wiring.Overrides(
        sources={}, credentials=serving.Issuer(), environ=fakes.ENVIRON
    )
    assert run(folder, "serve", parts=parts) == 2


REAL = """\
questions:
  - {name: revenue, text: "What was revenue?", family: needle,
     judge: number, gold: {kind: number, value: 1200}}
"""


def plan(folder: pathlib.Path, arms: str, more: str = "") -> pathlib.Path:
    """Writes a small plan over the families and a gold file.

    Args:
        folder: The test's folder.
        arms: The arms, as YAML.
        more: More top-level YAML.

    Returns:
        The plan file.
    """
    families = fakes.ROOT / "questions" / "families.yaml"
    (folder / "questions").mkdir(exist_ok=True)
    (folder / "questions" / "real.yaml").write_text(REAL, "utf-8")
    file = folder / "plan.yaml"
    file.write_text(
        f"arms: {arms}\nruns: 1\npools:\n"
        f"  synthetic: {{families: {families}}}\n"
        "  gold: {path: questions/real.yaml}\n" + more,
        "utf-8",
    )
    return file


def declining() -> wiring.Overrides:
    """Supplies two arms that decline everything.

    Returns:
        The overrides.
    """
    arms = {name: fakes.Arm(name, REFUSED) for name in ("full", "stripped")}
    return wiring.Overrides(
        arms=arms, commit=fakes.COMMIT, clock=building.clock
    )


def test_evaluate(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The report and its evidence land in runs/<timestamp>/.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder)
    argv = ("evaluate", "--plan", str(plan(folder, "[full, stripped]")))
    assert run(folder, *argv, parts=declining()) == 0
    assert "wrote runs" in capsys.readouterr().out
    out = folder / "runs" / STAMP
    assert (out / "report.md").read_text("utf-8").startswith("# Evaluation")
    assert "health" in json.loads((out / "report.json").read_text("utf-8"))
    kept = evidence.read(out)
    assert kept.commit == fakes.COMMIT
    settings = config.load(folder / "groundwork.yaml")
    assert kept.config == wiring.digest(settings)
    assert kept.report.arms() == ("full", "stripped")
    assert kept.report.pools["revenue"] == "gold"
    assert kept.sensitivity is None
    assert main.main(["evolve", "--run", str(out)]) == 0
    assert "|" in capsys.readouterr().out


AUDITED = """\
families:
  - {name: retail, auditor: ana@acme.com, date: 2026-11-30, sample: 9,
     passed: true}
"""


def test_audits(folder: pathlib.Path) -> None:
    """evaluation.audits is read, and the evidence keeps each audit.

    The retail family's gold is dual with no quantities to check, so
    its relations do not hold however its audit went.

    Args:
        folder: The test's folder.
    """
    fakes.settings(folder, evaluation={"audits": "audits.yaml"})
    argv = ("evaluate", "--plan", str(plan(folder, "[full]")))
    assert run(folder, *argv, parts=declining()) == 2
    (folder / "audits.yaml").write_text(AUDITED, "utf-8")
    assert run(folder, *argv, parts=declining()) == 0
    kept = evidence.read(folder / "runs" / STAMP)
    assert kept.report.audits == {
        "retail": report.Audit(relations=False, passed=True)
    }


RETAIL = "bigquery-public-data.thelook_ecommerce"
SHOP = {
    "name": "shop",
    "kind": "bigquery",
    "projects": ["bigquery-public-data"],
    "datasets": ["thelook_ecommerce"],
}
ROLES = {
    "paraphraser": {"provider": "gemini", "model": "words"},
    "synthesizer": {"provider": "gemini", "model": "drafts"},
    "solvers": [
        {"provider": "gemini", "model": "first"},
        {"provider": "claude", "model": "claude-second"},
    ],
    "triage": {"provider": "gemini", "model": "nurse"},
}
SQL = {
    "first": {
        "Orders by status?": "SELECT status, n FROM t",
        "All orders?": "SELECT COUNT(*) FROM t",
        "Orders by month?": "SELECT month, n FROM t",
    },
    "claude-second": {
        "Orders by status?": "SELECT n, status FROM t",
        "All orders?": "SELECT COUNT(1) FROM t",
        "Orders by month?": "UPDATE t SET n = 0 WHERE TRUE",
    },
}


def respond(name: str, prompt: str) -> object:
    """Replies as each agent role's model would.

    Args:
        name: The model's name.
        prompt: The prompt.

    Returns:
        The reply.
    """
    if name == "words":
        text = prompt.split("Question: ")[1].splitlines()[0]
        return {"variants": [f"Please answer: {text}", f"{text} 2099?"]}
    if name == "drafts":
        return {
            "questions": [
                {"text": "Orders by status?", "total": "All orders?"},
                {"text": "Orders by month?"},
            ]
        }
    if name == "nurse":
        return {"cause": "retrieval", "call": 1, "explanation": "No call."}
    question = prompt.split("Question: ")[1].splitlines()[0]
    return {"sql": SQL[name][question]}


def agents() -> wiring.Overrides:
    """Supplies declining arms, a retail source and the role models.

    Returns:
        The overrides.
    """
    asset = values.Asset(
        source="shop",
        name=f"{RETAIL}.orders",
        kind="table",
        columns=(values.Column("status", "STRING"),),
    )
    shop = selling.Source(
        {
            "SELECT status, n FROM t": (("open", 2), ("done", 3)),
            "SELECT n, status FROM t": ((3, "done"), (2, "open")),
            "SELECT COUNT(*) FROM t": ((5,),),
            "SELECT COUNT(1) FROM t": ((5,),),
        },
        [asset],
    )

    def model(chosen: config.Model) -> seams.Writer:
        """Builds a fake writer for one configured model.

        Args:
            chosen: The model.

        Returns:
            The writer.
        """
        return selling.Writer(
            chosen.model, lambda prompt: respond(chosen.model, prompt)
        )

    return dataclasses.replace(
        declining(), sources={"shop": shop}, identity="worker", models=model
    )


def test_agents(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Paraphrases and dual gold are admitted by code, refusals shown.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder, models=ROLES, sources=[SHOP])
    argv = ("evaluate", "--plan", str(plan(folder, "[full]")))
    assert run(folder, *argv, parts=agents()) == 0
    out = capsys.readouterr().out
    assert "paraphrases: " in out and "adds 2099" in out
    assert "dual: 1 admitted, 1 dropped" in out
    assert "dropped: Breach: " in out
    kept = evidence.read(folder / "runs" / STAMP)
    questions = {
        v.trial.question.name: v.trial.question for v in kept.report.verdicts
    }
    retail = [q for q in questions.values() if q.family == "retail"]
    assert [q.text for q in retail] == ["Orders by status?"]
    assert retail[0].gold.terms == {"total": 5.0, "part1": 2.0, "part2": 3.0}
    assert not retail[0].gates
    assert kept.report.audits == {
        "retail": report.Audit(relations=True, passed=False)
    }
    variants = [q for q in questions.values() if "paraphrase" in q.tags]
    assert variants and all(
        q.split is questions[q.name.removesuffix("-p1")].split
        for q in variants
    )


def test_triage(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Evolve adds a model's notes, flagged, keeping each class.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder)
    argv = ("evaluate", "--plan", str(plan(folder, "[full]")))
    assert run(folder, *argv, parts=declining()) == 0
    out = folder / "runs" / STAMP
    capsys.readouterr()
    assert run(folder, "evolve", "--run", str(out)) == 0
    plain = capsys.readouterr().out
    assert "## Triage" not in plain
    fakes.settings(folder, models={"triage": ROLES["triage"]})
    assert run(folder, "evolve", "--run", str(out), parts=agents()) == 0
    text = capsys.readouterr().out
    assert "## Triage" in text
    assert text.startswith(plain.rstrip("\n"))
    assert "| metric | retrieval | 1 | disagree, invalid | No call. |" in text


def test_split(folder: pathlib.Path) -> None:
    """--split keeps only the questions of one split.

    Args:
        folder: The test's folder.
    """
    fakes.settings(folder)
    argv = ("evaluate", "--plan", str(plan(folder, "[full]")))
    assert run(folder, *argv, "--split", "holdout", parts=declining()) == 0
    verdicts = evidence.read(folder / "runs" / STAMP).report.verdicts
    splits = {verdict.trial.question.split for verdict in verdicts}
    assert splits == {values.Split.HOLDOUT}


def test_real(folder: pathlib.Path) -> None:
    """evaluation.real fills the gold pool; the packs add adversaries.

    Args:
        folder: The test's folder.
    """
    fakes.settings(folder, packs=["finance"], evaluation={"real": "r.yaml"})
    (folder / "r.yaml").write_text(REAL, "utf-8")
    serving.catalog(folder / "bundle")
    file = folder / "plan.yaml"
    file.write_text(
        "arms: [full]\nruns: 1\npools: {adversarial: {count: 1}}\n",
        "utf-8",
    )
    parts = dataclasses.replace(declining(), packs=fakes.ROOT / "packs")
    assert run(folder, "evaluate", "--plan", str(file), parts=parts) == 0
    pools = evidence.read(folder / "runs" / STAMP).report.pools
    assert pools["revenue"] == "gold"
    assert "adversarial" in set(pools.values())
    (folder / "r.yaml").unlink()
    assert run(folder, "evaluate", "--plan", str(file), parts=parts) == 2


def test_mutations(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The self-test runs on request and its result is kept.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder, evaluation={"mutations": True})
    shelf = serving.catalog(folder / "bundle")
    before = {concept.path: concept for concept in shelf.load()}
    speaker = fakes.Speaker("glossary/pat", "never")
    parts = dataclasses.replace(
        declining(), subject=agent.Agent(speaker.converse), sources={}
    )
    bare = ("evaluate", "--plan", str(plan(folder, "[full]")))
    assert run(folder, *bare, parts=parts) == 2
    argv = ("evaluate", "--plan", str(plan(folder, "[full]", MUTATED)))
    assert run(folder, *argv, parts=parts) == 0
    assert "caught 0 of 1 mutations" in capsys.readouterr().out
    kept = evidence.read(folder / "runs" / STAMP)
    assert kept.sensitivity is not None
    assert (kept.sensitivity.caught, kept.sensitivity.total) == (0, 1)
    assert speaker.endpoints
    assert all(found.startswith(fakes.LOCAL) for found in speaker.endpoints)
    assert {concept.path: concept for concept in shelf.load()} == before
    wrong = (
        "evaluate",
        "--plan",
        str(plan(folder, "[full]", "mutations: [x]")),
    )
    assert run(folder, *wrong, parts=parts) == 2


MUTATED = "mutations: [visibility]\n"


def test_archive(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run is copied under evaluation.archive when it is set.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    prefix = "gs://acme-runs/groundwork"
    fakes.settings(folder, evaluation={"archive": prefix})
    sent: list[tuple[pathlib.Path, str]] = []
    parts = dataclasses.replace(
        declining(), upload=lambda file, uri: sent.append((file, uri))
    )
    argv = ("evaluate", "--plan", str(plan(folder, "[full]")))
    assert run(folder, *argv, parts=parts) == 0
    assert [uri for _, uri in sent] == [
        f"{prefix}/{STAMP}/{name}" for name in archive.FILES
    ]
    assert f"archived {prefix}/{STAMP}/evidence.json" in (
        capsys.readouterr().out
    )


def test_unarmed(folder: pathlib.Path) -> None:
    """An arm the plan names but nobody wires is misuse.

    Args:
        folder: The test's folder.
    """
    fakes.settings(folder)
    argv = ("evaluate", "--plan", str(plan(folder, "[full, managed]")))
    assert run(folder, *argv, parts=declining()) == 2


def admissible(folder: pathlib.Path, commit: str) -> str:
    """Writes admissible evidence for the folder's configuration.

    Args:
        folder: The test's folder.
        commit: The commit the evidence names.

    Returns:
        The evidence file's path.
    """
    digest = wiring.digest(config.load(folder / "groundwork.yaml"))
    file = folder / evidence.NAME
    file.write_text(evidence.dump(fakes.winning(digest, commit)), "utf-8")
    return str(file)


def test_deploy(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An admitted release is printed, and nothing runs.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder, deploy=fakes.DEPLOY)
    commands: list[list[str]] = []
    parts = wiring.Overrides(run=fakes.record(commands))
    path = admissible(folder, fakes.COMMIT)
    assert run(folder, "deploy", path, parts=parts) == 0
    printed = capsys.readouterr().out
    assert "the gate admitted commit 0123abc" in printed
    assert "docker build" in printed and "gcloud run deploy" in printed
    assert run(folder, "deploy", path, "--dry", parts=parts) == 0
    assert not commands


def test_apply(folder: pathlib.Path) -> None:
    """--apply runs each command, stopping at the first failure.

    Args:
        folder: The test's folder.
    """
    fakes.settings(folder, deploy=fakes.DEPLOY)
    path = admissible(folder, fakes.COMMIT)
    commands: list[list[str]] = []
    parts = wiring.Overrides(run=fakes.record(commands))
    assert run(folder, "deploy", path, "--apply", parts=parts) == 0
    assert commands[0][:2] == ["docker", "build"]
    assert "--no-allow-unauthenticated" in commands[2]
    failing: list[list[str]] = []
    parts = wiring.Overrides(run=fakes.record(failing, "push"))
    assert run(folder, "deploy", path, "--apply", parts=parts) == 1
    assert len(failing) == 2


def test_refused(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A refused gate exits 1 and lists every reason.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder, deploy=fakes.DEPLOY)
    path = admissible(folder, "")
    assert run(folder, "deploy", path) == 1
    printed = capsys.readouterr().out
    assert "the gate refused" in printed
    assert "names no bundle commit" in printed
    assert run(folder, "deploy", path, "--previous", path) == 1


def test_undeployable(folder: pathlib.Path) -> None:
    """Service mode never deploys, nor a config the gate did not see.

    Args:
        folder: The test's folder.
    """
    fakes.settings(folder, deploy=fakes.DEPLOY)
    path = admissible(folder, fakes.COMMIT)
    fakes.settings(folder, deploy=fakes.DEPLOY, access={"mode": "service"})
    assert run(folder, "deploy", path) == 2
    fakes.settings(folder, deploy={**fakes.DEPLOY, "instances": 3})
    assert run(folder, "deploy", path) == 2
    unstaffed = {k: v for k, v in fakes.DEPLOY.items() if k != "worker"}
    fakes.settings(folder, deploy=unstaffed)
    assert run(folder, "deploy", path) == 2
    server = fakes.DEPLOY["account"]
    fakes.settings(folder, deploy={**fakes.DEPLOY, "worker": server})
    path = admissible(folder, fakes.COMMIT)
    assert run(folder, "deploy", path) == 2


def test_hints(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Drift lines that cannot be read never stop the full reconcile.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder, watch={"remote": "origin"}, deploy=fakes.DEPLOY)
    refused = fakes.Source(name="events")
    parts = wiring.Overrides(
        sources={"warehouse": fakes.Source()},
        clock=building.clock,
        git=fakes.Git(),
        drift=refused,
        identity="worker",
    )
    assert run(folder, "watch", parts=parts) == 0
    printed = capsys.readouterr().out
    assert "drift: lines not read: only SELECT may run" in printed
    assert "changes" in printed


def test_development(folder: pathlib.Path) -> None:
    """Service mode serves without a signing secret or a Google client.

    Args:
        folder: The test's folder.
    """
    server = {
        "url": "http://localhost:8080",
        "development": {"principal": "dev@example.com", "enabled": True},
    }
    fakes.settings(folder, server=server, access={"mode": "service"})
    serving.catalog(folder / "bundle")
    apps: list[Any] = []
    parts = wiring.Overrides(
        sources={}, credentials=serving.Issuer(), environ={}, serve=apps.append
    )
    assert run(folder, "serve", parts=parts) == 0
    assert isinstance(apps[0], starlette.applications.Starlette)


def test_unsigned(folder: pathlib.Path) -> None:
    """User mode still refuses to serve without its signing secret.

    Args:
        folder: The test's folder.
    """
    fakes.settings(folder, access={"mode": "user"})
    serving.catalog(folder / "bundle")
    apps: list[Any] = []
    parts = wiring.Overrides(
        sources={}, credentials=serving.Issuer(), environ={}, serve=apps.append
    )
    assert run(folder, "serve", parts=parts) == 2
    assert not apps


def test_bridge(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Bridge scores a corpus with no configuration, under runs/.

    Args:
        folder: The working folder.
        capsys: Captures the output.
    """
    root = bridge.make(folder / "corpus")
    moment = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
    parts = wiring.Overrides(clock=lambda: moment)
    argv = ["bridge", str(root), "--arm", "table", "--history", "none"]
    assert main.main([*argv, "--resamples", "20"], parts) == 0
    out = folder / "runs" / f"bridge-{STAMP}"
    loaded = json.loads((out / "bridge.json").read_text(encoding="utf-8"))
    assert loaded["options"]["arms"] == ["table"]
    assert (
        (out / "bridge.md")
        .read_text(encoding="utf-8")
        .startswith("# Bridge evaluation")
    )
    assert "table none: recall@5 1.0" in capsys.readouterr().out
    assert main.main(["bridge", str(folder / "absent")]) == 2
    parsed = main.parser().parse_args(
        ["bridge", "c", "--history", "full", "--history", "ablated"]
    )
    assert parsed.history == ["full", "ablated"] and parsed.arm is None
    assert parsed.schema == "full" and not parsed.decoys
    scaled = [
        *argv,
        "--schema",
        "found",
        "--decoys",
        "stale",
        "--scale",
        "1",
        "--budget",
        "50",
        "--budget",
        "400",
        "--resamples",
        "20",
        "--out",
        str(folder / "scaled"),
    ]
    assert main.main(scaled, parts) == 0
    loaded = json.loads(
        (folder / "scaled" / "bridge.json").read_text(encoding="utf-8")
    )
    assert loaded["options"]["budgets"] == [50, 400]
    assert loaded["options"]["schema"] == "found"
    assert loaded["copies"][0]["kind"] == "stale"


def test_scaled(folder: pathlib.Path) -> None:
    """Solve asks among decoys, showing each arm the schema it reached.

    Args:
        folder: The working folder.
    """
    root = bridge.make(folder / "corpus")
    (folder / "groundwork.yaml").write_text(
        "version: '0.5'\n"
        "models:\n"
        "  agent: {provider: litellm, model: ollama/solver,"
        " thinking: false}\n",
        "utf-8",
    )
    parts = wiring.Overrides(models=lambda chosen: solved.Solver())
    argv = [
        "solve",
        str(root),
        "--arm",
        "bare",
        "--arm",
        "harness",
        "--history",
        "ablated",
        "--schema",
        "found",
        "--decoys",
        "synonym",
        "--scale",
        "1",
        "--budget",
        "300",
        "--out",
        "found",
    ]
    assert run(folder, *argv, parts=parts) == 0
    kept = json.loads(
        (folder / "found" / "solve.json").read_text(encoding="utf-8")
    )
    assert kept["options"]["schema"] == "found"
    assert kept["options"]["decoys"] == "synonym"
    assert all(trial["spent"] <= 300 for trial in kept["trials"])
    assert "only the tables and columns" in (
        (folder / "found" / "solve.md").read_text(encoding="utf-8")
    )


def test_solve(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Solve asks the agent model and resumes from its kept replies.

    Args:
        folder: The working folder.
        capsys: Captures the output.
    """
    root = bridge.make(folder / "corpus")
    (folder / "groundwork.yaml").write_text(
        "version: '0.5'\n"
        "models:\n"
        "  agent: {provider: litellm, model: ollama/solver,"
        " thinking: false}\n",
        "utf-8",
    )
    moment = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
    seen: list[config.Model] = []

    def made(chosen: config.Model) -> seams.Writer:
        """Builds the stand-in solver for the configured model.

        Args:
            chosen: The configured agent model.

        Returns:
            The solver.
        """
        seen.append(chosen)
        return solved.Solver()

    parts = wiring.Overrides(clock=lambda: moment, models=made)
    argv = [
        "solve",
        str(root),
        "--arm",
        "bare",
        "--arm",
        "bridge",
        "--history",
        "none",
        "--renamed",
        "--resamples",
        "20",
    ]
    assert run(folder, *argv, parts=parts) == 0
    assert seen[0].thinking is False
    out = folder / "runs" / f"solve-{STAMP}"
    loaded = json.loads((out / "solve.json").read_text(encoding="utf-8"))
    assert loaded["options"]["arms"] == ["bare", "bridge"]
    assert len(loaded["trials"]) == 3 * 2 * 2
    assert (
        (out / "solve.md")
        .read_text(encoding="utf-8")
        .startswith("# Execution accuracy")
    )
    printed = capsys.readouterr().out
    assert "original bridge none: accuracy" in printed
    assert "0 replies from the cache" in printed
    assert "unanswered, counted wrong" in printed
    assert "First: model: the model is down" in printed
    assert run(folder, *argv, "--out", "again", parts=parts) == 0
    printed = capsys.readouterr().out
    assert "from the cache, 0 from the model" in printed
    assert "replies from the cache, 0 from the model" in printed
    assert (folder / ".groundwork" / "cache" / "replies").is_dir()
    line = "  agent: {provider: litellm, model: ollama/solver, thinking: false"
    for bound, fresh in ((", deadline: 90s", False), (", reply: 64", True)):
        (folder / "groundwork.yaml").write_text(
            f"version: '0.5'\nmodels:\n{line}{bound}}}\n", "utf-8"
        )
        assert run(folder, *argv, "--out", bound[2:7], parts=parts) == 0
        printed = capsys.readouterr().out
        assert ("0 replies from the cache" in printed) is fresh
        assert ("replies from the cache, 0 from the model" in printed) is (
            not fresh
        )
    steady = ("--out", "steady", "--repeat", "3")
    assert run(folder, *argv, *steady, parts=parts) == 0
    printed = capsys.readouterr().out
    assert "determinism: 3 of 3 replies identical when asked again" in printed
    loaded = json.loads(
        (folder / "steady" / "solve.json").read_text(encoding="utf-8")
    )
    assert loaded["determinism"]["fraction"] == 1.0
    assert run(folder, *argv, "--repeat", "-1", parts=parts) == 2
    assert run(folder, "solve", str(folder / "absent")) == 2


def test_talk(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The agent arm talks through the speaker, then from kept turns.

    Args:
        folder: The working folder.
        capsys: Captures the output.
    """
    root = bridge.make(folder / "corpus")
    (folder / "groundwork.yaml").write_text(
        "version: '0.5'\n"
        "models:\n"
        "  agent: {provider: litellm, model: ollama/solver}\n",
        "utf-8",
    )
    moment = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
    explorer = solved.Explorer()
    talking = wiring.Overrides(
        clock=lambda: moment,
        models=lambda chosen: solved.Solver(),
        speaker=explorer,
    )
    asking = ["solve", str(root), "--arm", "agent", "--history", "none"]
    assert run(folder, *asking, "--steps", "3", parts=talking) == 0
    asked = len(explorer.seen)
    capsys.readouterr()
    again = [*asking, "--steps", "3", "--out", "agentagain"]
    assert run(folder, *again, parts=talking) == 0
    loaded = json.loads(
        (folder / "agentagain" / "solve.json").read_text(encoding="utf-8")
    )
    assert loaded["options"]["steps"] == 3
    traced = [trial for trial in loaded["trials"] if trial["trace"]]
    assert traced and traced[0]["trace"][0]["tool"] == "search"
    assert "4 replies from the cache, 0 from the model" in (
        capsys.readouterr().out
    )
    assert len(explorer.seen) == asked + 1


def test_smoke(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Smoke asks the served product and fails when no tool is called.

    Args:
        folder: The working folder.
        capsys: Captures the output.
    """
    root = bridge.make(folder / "corpus")
    (folder / "groundwork.yaml").write_text("version: '0.5'\n", "utf-8")
    moment = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
    caller = smoking.Caller()
    parts = wiring.Overrides(
        clock=lambda: moment, subject=agent.Agent(caller.converse)
    )
    argv = ["smoke", str(root), "--database", "shop", "--limit", "2"]
    assert run(folder, *argv, parts=parts) == 0
    out = folder / "runs" / f"smoke-{STAMP}" / "smoke.json"
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert loaded["history"] == "full"
    assert loaded["summary"]["questions"] == 2
    printed = capsys.readouterr().out
    assert "2 questions: 2 called a tool" in printed
    assert "  t1: correct; tools search,query; 0 failed" in printed

    def silent(
        text: str,
        scenario: values.Scenario | None,
        endpoint: str,
        token: str,
    ) -> agent.Transcript:
        """Answers without calling any tool.

        Args:
            text: The question.
            scenario: Unused.
            endpoint: Unused.
            token: Unused.

        Returns:
            A reply with no calls.
        """
        del text, scenario, endpoint, token
        return agent.Transcript("No idea.")

    quiet = wiring.Overrides(clock=lambda: moment, subject=agent.Agent(silent))
    assert run(folder, *argv, "--out", "quiet", parts=quiet) == 1

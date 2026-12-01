# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: every command, its arguments and its exit codes."""

import json
import pathlib
import tempfile
from collections.abc import Iterator, Sequence
from typing import Any

import pytest
import starlette.applications

from groundwork.cli import evidence
from groundwork.cli import main
from groundwork.cli import wiring
from groundwork.core import errors
from groundwork.core import values
from groundwork.settings import config
from tests.build import fakes as building
from tests.cli import fakes
from tests.documents import fakes as documents
from tests.documents import pipeline as statements
from tests.server import fakes as serving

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

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder)
    parts = wiring.Overrides(
        sources={"warehouse": fakes.Source()}, clock=building.clock
    )
    assert run(folder, "watch", parts=parts) == 0
    assert "changes" in capsys.readouterr().out
    assert run(folder, "watch", "warehouse", parts=parts) == 0
    assert run(folder, "watch", "--source", "warehouse", parts=parts) == 0
    both = ("watch", "warehouse", "--source", "other")
    assert run(folder, *both, parts=parts) == 2
    assert run(folder, "watch", "missing", parts=parts) == 2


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
        documents={"statements": {"bucket": "gs://filings/"}},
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
    assert run(folder, "extract", parts=reading(statements.TEXTS)) == 1
    assert "loaded, 2 loaded, 3 held" in capsys.readouterr().out
    notes = reading(["Notes only"])
    assert run(folder, "extract", "statements", parts=notes) == 0
    assert "unlocated, 0 loaded, 0 held" in capsys.readouterr().out


def test_unread(folder: pathlib.Path) -> None:
    """No reader, or an unknown collection, is misuse.

    Args:
        folder: The test's folder.
    """
    collection(folder)
    parts = wiring.Overrides(packs=fakes.ROOT / "packs")
    assert run(folder, "extract", parts=parts) == 2
    texts = reading(statements.TEXTS)
    assert run(folder, "extract", "other", parts=texts) == 2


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


def test_stdio(folder: pathlib.Path) -> None:
    """Only streamable HTTP carries the caller's token.

    Args:
        folder: The test's folder.
    """
    server = {"url": "http://localhost", "secret": "SIGNING"}
    fakes.settings(folder, server={**server, "transport": "stdio"})
    parts = wiring.Overrides(
        sources={}, credentials=serving.Issuer(), environ=fakes.ENVIRON
    )
    assert run(folder, "serve", parts=parts) == 2


def plan(folder: pathlib.Path, arms: str) -> pathlib.Path:
    """Writes a small plan over the families file.

    Args:
        folder: The test's folder.
        arms: The arms, as YAML.

    Returns:
        The plan file.
    """
    families = fakes.ROOT / "questions" / "families.yaml"
    file = folder / "plan.yaml"
    file.write_text(
        f"arms: {arms}\nruns: 1\npools:\n"
        f"  synthetic: {{families: {families}}}\n"
        "  gold: {path: questions/real.yaml}\n",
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
    assert "gold pool" in capsys.readouterr().out
    out = folder / "runs" / STAMP
    assert (out / "report.md").read_text("utf-8").startswith("# Evaluation")
    assert "health" in json.loads((out / "report.json").read_text("utf-8"))
    kept = evidence.read(out)
    assert kept.commit == fakes.COMMIT
    settings = config.load(folder / "groundwork.yaml")
    assert kept.config == wiring.digest(settings)
    assert kept.report.arms() == ("full", "stripped")
    assert main.main(["evolve", "--run", str(out)]) == 0
    assert "|" in capsys.readouterr().out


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

# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Fakes: configurations, sources and evidence for the CLI tests."""

import pathlib
from collections.abc import Sequence
from typing import Any

import yaml

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import report
from groundwork.release import gate
from groundwork.sources import fingerprints

ROOT = pathlib.Path(__file__).resolve().parents[2]
SIGNING = "s" * 32
ENVIRON = {"SIGNING": SIGNING, "CLIENT": "client", "PASSWORD": "password"}
COMMIT = "0123abc"
ASSET = values.Asset(
    source="warehouse",
    name="acme.sales.orders",
    kind="table",
    columns=(values.Column("id", "INT64", key=True),),
)
DEPLOY: dict[str, Any] = {
    "project": "acme",
    "region": "us-central1",
    "account": "server@acme.iam.gserviceaccount.com",
    "scheduler": "scheduler@acme.iam.gserviceaccount.com",
    "groups": ["analysts@acme.com"],
}


def settings(folder: pathlib.Path, **blocks: Any) -> pathlib.Path:
    """Writes a configuration whose bundle lives in a folder.

    Args:
        folder: The folder for the file and the bundle.
        **blocks: Top-level blocks added to the minimal file.

    Returns:
        The configuration file.
    """
    document: dict[str, Any] = {
        "version": "0.5",
        "bundle": {"path": str(folder / "bundle")},
        "server": {"url": "http://localhost:8080", "secret": "SIGNING"},
        "access": {"mode": "group", "groups": {"analysts": "r@acme.com"}},
    }
    document.update(blocks)
    file = folder / "groundwork.yaml"
    file.write_text(yaml.safe_dump(document), encoding="utf-8")
    return file


class Source:
    """A source that grants reads and refuses writes, unless told not.

    Attributes:
        name: The configured source name.
        assets: What survey returns.
        readable: Whether authorize grants.
        guarded: Whether query refuses a write as a breach.
        broken: An error survey raises, if any.
        statements: Every statement queried.
    """

    def __init__(
        self,
        name: str = "warehouse",
        assets: Sequence[values.Asset] = (ASSET,),
        readable: bool = True,
        guarded: bool = True,
    ) -> None:
        """Creates the source.

        Args:
            name: The configured source name.
            assets: What survey returns.
            readable: Whether authorize grants.
            guarded: Whether query refuses a write as a breach.
        """
        self.name = name
        self.assets = list(assets)
        self.readable = readable
        self.guarded = guarded
        self.broken: errors.Error | None = None
        self.statements: list[str] = []

    def survey(self) -> list[values.Asset]:
        """Lists the assets.

        Returns:
            The assets.

        Raises:
            groundwork.core.errors.Error: The configured failure.
        """
        if self.broken is not None:
            raise self.broken
        return list(self.assets)

    def fingerprint(self, asset: values.Asset) -> values.Fingerprint:
        """Fingerprints an asset as the real sources do.

        Args:
            asset: The asset.

        Returns:
            The fingerprint.
        """
        return fingerprints.fingerprint(asset)

    def profile(
        self, asset: values.Asset, claims: Sequence[values.Claim]
    ) -> values.Profile:
        """Reports every claim as holding.

        Args:
            asset: The asset.
            claims: The claims.

        Returns:
            An empty profile.
        """
        del asset, claims
        return values.Profile(rows=1, modified=None)

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Grants or refuses as configured.

        Args:
            asset: The asset.
            credentials: The caller's credentials.

        Returns:
            Whether the source grants reads.
        """
        del asset, credentials
        return self.readable

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Refuses writes when guarded, else answers anything.

        Args:
            statement: The statement.
            credentials: The caller's credentials.
            limits: The caps.

        Returns:
            An empty receipt.

        Raises:
            groundwork.core.errors.Breach: The source is guarded and
                the statement writes.
        """
        del credentials, limits
        self.statements.append(statement)
        if self.guarded and not statement.startswith("SELECT"):
            raise errors.Breach("only SELECT may run")
        return values.Receipt(source=self.name, statement=statement)


class Arm:
    """An arm that answers every question with one fixed reply.

    Attributes:
        name: The arm's name.
        reply: The answer it gives.
    """

    def __init__(self, name: str, reply: values.Answer) -> None:
        """Creates the arm.

        Args:
            name: The arm's name.
            reply: The answer it gives.
        """
        self.name = name
        self.reply = reply

    def answer(
        self, question: values.Question, principal: values.Principal
    ) -> values.Answer:
        """Gives the fixed reply.

        Args:
            question: The question.
            principal: The caller.

        Returns:
            The reply.
        """
        del question, principal
        return self.reply


def verdict(
    name: str, arm: str, passed: bool, judge: str = "number"
) -> values.Verdict:
    """Builds one holdout verdict.

    Args:
        name: The question's name.
        arm: The arm's name.
        passed: Whether it passed.
        judge: The judge's name.

    Returns:
        The verdict, with a plain answer.
    """
    question = values.Question(
        name=name,
        text="?",
        family="needle",
        judge=judge,
        gold=values.Gold(kind="number", value=1),
        split=values.Split.HOLDOUT,
    )
    return values.Verdict(
        values.Trial(question, arm), judge, passed, answer=values.Answer("1")
    )


def winning(config: str, commit: str = COMMIT) -> gate.Evidence:
    """Builds evidence the gate admits for a first deploy.

    Args:
        config: The configuration hash it names.
        commit: The bundle commit it names.

    Returns:
        Twenty holdout questions full answers and stripped does not,
        and one access case both pass.
    """
    found = [
        verdict(f"q{index}", arm, arm == "full")
        for index in range(20)
        for arm in ("full", "stripped")
    ]
    found += [
        verdict("guard", arm, True, "access") for arm in ("full", "stripped")
    ]
    result = report.Report(tuple(found), resamples=200)
    return gate.Evidence(result, commit, config)


def record(found: list[list[str]], fail: str = "") -> Any:
    """Makes a command runner that records each command.

    Args:
        found: Where each command is recorded.
        fail: A word whose command exits non-zero.

    Returns:
        The runner.
    """

    def run(argv: list[str]) -> int:
        """Records one command.

        Args:
            argv: The command.

        Returns:
            One when the command holds the failing word, else zero.
        """
        found.append(argv)
        return 1 if fail and fail in argv else 0

    return run

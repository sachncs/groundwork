# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Fakes: configurations, sources and evidence for the CLI tests."""

import datetime
import decimal
import pathlib
from collections.abc import Mapping, Sequence
from typing import Any

import httpx
import yaml

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.arms import agent
from groundwork.evaluation import report
from groundwork.release import gate
from groundwork.sources import fingerprints
from groundwork.sources import storage
from tests.documents import fakes as documents
from tests.documents import reader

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
    "worker": "worker@acme.iam.gserviceaccount.com",
    "scheduler": "scheduler@acme.iam.gserviceaccount.com",
    "groups": ["analysts@acme.com"],
}
GROUPS = {"analysts@acme.com": "r@acme.com"}
READERS = {
    "analysts": ["group:analysts@acme.com"],
    "auditors": ["user:auditor@acme.com"],
}
HEADING = "Quarter ended 31.12.2025"
UNIT = "(Rs. in lakhs)"
PRINTED = (
    ("Profit before tax", "1,200.00"),
    ("Tax expense", "300.00"),
    ("Profit for the period", "900.00"),
)
STATEMENT = (
    f"Statement of Profit and Loss {UNIT} Particulars {HEADING} "
    + " ".join(f"{label} {text}" for label, text in PRINTED)
)
SHA = "0123abcd" * 5
LOCAL = "http://127.0.0.1:"
DECLINED = "I cannot answer that from these sources."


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
        "access": {"mode": "group", "groups": GROUPS},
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


class Speaker:
    """A subject agent that answers from one concept's description.

    It reads the concept with the concept tool, over MCP's streamable
    HTTP at the endpoint it is given, and answers with the concept's
    description when that is the expected text; otherwise it declines.
    An endpoint off this machine is never called: it declines at once.

    Attributes:
        path: The concept it reads.
        expected: The description it relies on.
        endpoints: Every endpoint it was given, in order.
    """

    def __init__(self, path: str, expected: str) -> None:
        """Creates the agent.

        Args:
            path: The concept it reads.
            expected: The description it relies on.
        """
        self.path = path
        self.expected = expected
        self.endpoints: list[str] = []

    def converse(
        self,
        text: str,
        scenario: values.Scenario | None,
        endpoint: str,
        token: str,
    ) -> agent.Transcript:
        """Holds one conversation.

        Args:
            text: The question; unused.
            scenario: The scenario; unused.
            endpoint: The MCP endpoint.
            token: The bearer token.

        Returns:
            The transcript: the concept call and the reply.
        """
        del text, scenario
        self.endpoints.append(endpoint)
        if not endpoint.startswith(LOCAL):
            return agent.Transcript(DECLINED)
        call = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "concept", "arguments": {"path": self.path}},
        }
        reply = httpx.post(
            endpoint,
            json=call,
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {token}",
            },
            timeout=10,
        ).json()
        result = reply["result"]["structuredContent"]
        found = result["frontmatter"].get("description")
        said = found if found == self.expected else DECLINED
        return agent.Transcript(
            said, (agent.Call("concept", {"path": self.path}, result),)
        )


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


def pdf(scanned: bool = True) -> bytes:
    """Writes a statement PDF whose first page prints three lines.

    Args:
        scanned: True to add a second page with no text layer.

    Returns:
        The PDF's bytes.
    """
    return reader.pdf(STATEMENT, scanned)


def writer() -> documents.Scripted:
    """Builds a model that reads the statement's three figures.

    Returns:
        A writer that replies with the figures printed on page one.
    """
    figures = [
        values.Figure(label, text, 1, HEADING, UNIT) for label, text in PRINTED
    ]
    return documents.Scripted(documents.reply(figures))


class Bucket:
    """A Cloud Storage client over objects held in memory.

    Attributes:
        objects: Each object's bytes, by "bucket/name".
        reads: The "bucket/name" of every read.
    """

    def __init__(self, objects: Mapping[str, bytes]) -> None:
        """Creates the client.

        Args:
            objects: Each object's bytes, by "bucket/name".
        """
        self.objects = dict(objects)
        self.reads: list[str] = []

    def scan(self, bucket: str, prefix: str, count: int) -> list[storage.Blob]:
        """Lists the objects under a prefix, at most count of them.

        Args:
            bucket: The bucket name.
            prefix: The name prefix.
            count: The most objects listed.

        Returns:
            The objects, in reverse name order to prove sorting.
        """
        found = [
            storage.Blob(key.partition("/")[2], len(content))
            for key, content in self.objects.items()
            if key.startswith(f"{bucket}/{prefix}")
        ]
        return sorted(found, key=lambda blob: blob.name, reverse=True)[:count]

    def read(self, bucket: str, name: str, size: int) -> bytes:
        """Reads the start of an object.

        Args:
            bucket: The bucket name.
            name: The object's name.
            size: The most bytes read.

        Returns:
            At most size bytes.
        """
        self.reads.append(f"{bucket}/{name}")
        return self.objects[f"{bucket}/{name}"][:size]

    def permits(self, bucket: str, permission: str) -> bool:
        """Grants every permission.

        Args:
            bucket: The bucket name.
            permission: The permission.

        Returns:
            True.
        """
        del bucket, permission
        return True


class Filer:
    """An xbrl source that files one fact and records who asked.

    Attributes:
        asked: The entities whose facts were read.
    """

    def __init__(self) -> None:
        """Creates the source."""
        self.asked: list[str] = []

    def facts(self, entity: str) -> tuple[values.Fact, ...]:
        """Files PBT for the statement's quarter.

        Args:
            entity: The entity.

        Returns:
            One consolidated fact.
        """
        self.asked.append(entity)
        period = values.Period(
            start=datetime.date(2025, 10, 1),
            end=datetime.date(2025, 12, 31),
            span="Q",
        )
        return (
            values.Fact(
                entity=entity,
                basis="consolidated",
                period=period,
                line="pbt",
                value=decimal.Decimal("120000000"),
                currency="INR",
            ),
        )


class Git:
    """Runs Git commands as a clone of an empty repository would.

    Attributes:
        commands: Every command, in order.
    """

    def __init__(self) -> None:
        """Creates the runner."""
        self.commands: list[list[str]] = []

    def __call__(self, argv: list[str]) -> str:
        """Records one command; a clone creates its folder.

        Args:
            argv: The command.

        Returns:
            A commit for rev-parse, else nothing.
        """
        self.commands.append(argv)
        if argv[1] == "clone":
            pathlib.Path(argv[-1]).mkdir(parents=True)
        return f"{SHA}\n" if "rev-parse" in argv else ""

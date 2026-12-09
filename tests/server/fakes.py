# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Fakes for the server tests: platform, credentials, vault and bundle.

They stand in for BigQuery, Google credentials, Firestore and KMS, so
every tool can run as a caller without a network. catalog() writes a
small bundle in which ada may read the orders table but not the
salaries table, and only the hr group may see the bonus term.

Typical use:

    >>> from groundwork.core import values
    >>> issuer = Issuer()
    >>> issuer.issue(values.Principal(name="ada@example.com"))
    'credentials:ada@example.com'
"""

import dataclasses
import datetime
import decimal
import logging
import pathlib
import threading
import types
from collections.abc import Mapping, Sequence
from typing import Any

from google.api_core import exceptions

from groundwork.bundle import bundle
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.credentials import vault as vaults
from groundwork.retrieval import search
from groundwork.server import access
from groundwork.server import budget as budgets
from groundwork.server import directory as directories
from groundwork.server import journal as journals
from groundwork.server import parameters
from groundwork.server import tools
from groundwork.sources import bigquery

NOW = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
ADA = values.Principal(name="ada@example.com", groups=("finance",))
ORDERS = "acme.sales.orders"
SALARIES = "acme.hr.salaries"
COMPUTATION = (
    "SELECT SUM(pat) AS pat FROM acme.fin.facts"
    " WHERE basis = @basis AND entity IN UNNEST(@entities)"
)
ATTESTER = "SELECT COUNT(*) > 0 AS passed FROM acme.fin.facts -- attest"


def clock() -> datetime.datetime:
    """Reads a fixed moment, so freshness is deterministic.

    Returns:
        The first of December 2026, UTC.
    """
    return NOW


class Issuer:
    """Issues a recognizable stand-in for each caller's credentials.

    Attributes:
        name: The mode's name.
        denied: Principal names that have no grant.
        calls: How many times credentials were issued.
    """

    name = "user"

    def __init__(self, denied: Sequence[str] = ()) -> None:
        """Creates the issuer.

        Args:
            denied: Principal names that have no grant.
        """
        self.denied = set(denied)
        self.calls = 0

    def issue(self, principal: values.Principal) -> object:
        """Issues stand-in credentials.

        Args:
            principal: The caller.

        Returns:
            "credentials:" followed by the caller's name.

        Raises:
            groundwork.core.errors.Denial: The caller has no grant.
        """
        self.calls += 1
        if principal.name in self.denied:
            raise errors.Denial(f"{principal.name} has not granted access")
        return f"credentials:{principal.name}"


class Engine:
    """A BigQuery client acting for one caller.

    Attributes:
        credentials: The caller's credentials.
        platform: The platform it belongs to.
    """

    def __init__(self, credentials: object, platform: "Platform") -> None:
        """Creates the client.

        Args:
            credentials: The caller's credentials.
            platform: The platform it belongs to.
        """
        self.credentials = credentials
        self.platform = platform

    def plan(self, statement: str, limits: values.Limits) -> bigquery.Result:
        """Estimates a statement.

        Args:
            statement: The SQL.
            limits: The caps.

        Returns:
            The platform's estimate, small by default.
        """
        del statement, limits  # Unused: every estimate is the same.
        return bigquery.Result(bytes=self.platform.size)

    def run(
        self, statement: str, limits: values.Limits | None = None
    ) -> bigquery.Result:
        """Runs a statement and records it.

        Args:
            statement: The SQL.
            limits: The caps.

        Returns:
            One row holding 7, billed at the platform's price.
        """
        del limits  # Unused: the answer is fixed.
        self.platform.log.append((statement, self.credentials))
        return bigquery.Result(
            job="job",
            columns=("n",),
            rows=((7,),),
            billed=self.platform.billed,
        )

    def permits(self, table: str, permission: str) -> bool:
        """Tests the caller's permission on a table.

        Args:
            table: The table.
            permission: The IAM permission.

        Returns:
            True when the platform grants the caller the table.
        """
        del permission  # Unused: only getData is ever asked.
        return (self.credentials, table) in self.platform.grants

    def locate(self, dataset: str) -> str:
        """Finds a dataset's location.

        Args:
            dataset: The dataset.

        Returns:
            Always "US".
        """
        del dataset  # Unused: every dataset is in the US.
        return "US"


class Platform:
    """A BigQuery that knows who may read which table.

    Attributes:
        grants: Pairs of credentials and the tables they may read.
        log: Each statement run, with the credentials it ran as.
        asked: How many times a permission was tested.
        size: The bytes every dry run estimates.
        billed: The bytes every statement run bills.
    """

    def __init__(self, grants: Sequence[tuple[object, str]]) -> None:
        """Creates the platform.

        Args:
            grants: Pairs of credentials and readable tables.
        """
        self.grants = set(grants)
        self.log: list[tuple[str, object]] = []
        self.asked = 0
        self.size = 1
        self.billed = 3

    def connect(self, credentials: object, project: str) -> Engine:
        """Builds a client for a caller.

        Args:
            credentials: The caller's credentials.
            project: The project; ignored.

        Returns:
            The client.
        """
        del project  # Unused: there is one project.
        self.asked += 1
        return Engine(credentials, self)


class Jobs:
    """Records parameterized jobs and answers them.

    Attributes:
        verdict: What the attester returns.
        calls: Each submit's statement, parameters, credentials and
            dry flag.
        size: The bytes a dry run reports, and a computation bills.
        gone: BigQuery's not-found message every job fails with, if
            set.
    """

    def __init__(
        self, verdict: object = True, size: int = 10, gone: str = ""
    ) -> None:
        """Creates the recorder.

        Args:
            verdict: What the attester returns.
            size: The bytes a dry run reports.
            gone: When set, BigQuery's not-found message every job
                fails with.
        """
        self.verdict = verdict
        self.size = size
        self.gone = gone
        self.calls: list[
            tuple[str, tuple[parameters.Parameter, ...], object, bool]
        ] = []

    def submit(
        self,
        statement: str,
        bound: Sequence[parameters.Parameter],
        credentials: object,
        limits: values.Limits,
        dry: bool,
    ) -> bigquery.Result:
        """Answers one job.

        Args:
            statement: The SQL.
            bound: The bound parameters.
            credentials: The caller's credentials.
            limits: The caps; unused.
            dry: True for an estimate.

        Returns:
            An estimate, the attester's verdict, or one PAT row.

        Raises:
            google.api_core.exceptions.NotFound: A table is gone.
        """
        del limits  # Unused: the answers are fixed.
        self.calls.append((statement, tuple(bound), credentials, dry))
        if self.gone:
            missing: Any = exceptions.NotFound
            raise missing(self.gone)
        if dry:
            return bigquery.Result(job="plan", bytes=self.size)
        if "attest" in statement:
            return bigquery.Result(
                job="check", columns=("passed",), rows=((self.verdict,),)
            )
        return bigquery.Result(
            job="run",
            bytes=self.size,
            billed=self.size,
            columns=("pat",),
            rows=((decimal.Decimal("1234.50"),),),
        )


class Logbook:
    """A logs source that records the statements it is asked.

    Attributes:
        name: The configured source name.
        calls: Each statement with the credentials it ran as.
    """

    def __init__(self, name: str = "logs") -> None:
        """Creates the source.

        Args:
            name: The configured source name.
        """
        self.name = name
        self.calls: list[tuple[str, object]] = []

    def survey(self) -> list[values.Asset]:
        """Lists no assets.

        Returns:
            Nothing.
        """
        return []

    def fingerprint(self, asset: values.Asset) -> values.Fingerprint:
        """Fingerprints an asset trivially.

        Args:
            asset: The asset.

        Returns:
            A fingerprint of its name.
        """
        return values.Fingerprint(asset.name, "", "")

    def profile(
        self, asset: values.Asset, claims: Sequence[values.Claim]
    ) -> values.Profile:
        """Profiles nothing.

        Args:
            asset: The asset.
            claims: The claims.

        Returns:
            An empty profile.
        """
        del asset, claims  # Unused: logs assert nothing.
        return values.Profile(rows=None, modified=None)

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Grants every log.

        Args:
            asset: The asset.
            credentials: The caller's credentials.

        Returns:
            True.
        """
        del asset, credentials  # Unused: every log is readable.
        return True

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Records a statement.

        Args:
            statement: The filter.
            credentials: The caller's credentials.
            limits: The caps; unused.

        Returns:
            A receipt with one entry.
        """
        del limits  # Unused: the answer is fixed.
        self.calls.append((statement, credentials))
        return values.Receipt(
            source=self.name, statement=statement, rows=(("entry",),)
        )


class Gone(Logbook):
    """A source whose every query finds its table gone.

    Attributes:
        message: What the platform said.
    """

    def __init__(self, message: str, name: str = "warehouse") -> None:
        """Creates the source.

        Args:
            message: What the platform says on every query.
            name: The configured source name.
        """
        super().__init__(name)
        self.message = message

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Records a statement and finds its table gone.

        Args:
            statement: The statement.
            credentials: The caller's credentials.
            limits: The caps; unused.

        Raises:
            groundwork.core.errors.Drift: Always.
        """
        del limits  # Unused: nothing runs.
        self.calls.append((statement, credentials))
        raise errors.Drift(self.message)


class Lines(logging.Handler):
    """Keeps every message logged to it.

    Attributes:
        lines: The messages, in order.
    """

    def __init__(self) -> None:
        """Starts with no lines."""
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Keeps one message.

        Args:
            record: The log record.
        """
        self.lines.append(record.getMessage())


def journal() -> tuple[journals.Journal, Lines]:
    """Builds a journal whose lines are kept, stamped at NOW.

    Returns:
        The journal and what it logged.
    """
    kept = Lines()
    logger = logging.getLogger(f"tests.journal.{id(kept)}")
    logger.addHandler(kept)
    logger.propagate = False
    return journals.Journal(logger, clock), kept


class Memory:
    """A vault store held in a dictionary.

    Attributes:
        records: The sealed tokens, by principal name.
    """

    def __init__(self) -> None:
        """Creates an empty store."""
        self.records: dict[str, bytes] = {}

    def get(self, name: str) -> bytes | None:
        """Reads a record.

        Args:
            name: The principal's name.

        Returns:
            The record, or None.
        """
        return self.records.get(name)

    def put(self, name: str, blob: bytes) -> None:
        """Writes a record.

        Args:
            name: The principal's name.
            blob: The sealed token.
        """
        self.records[name] = blob

    def delete(self, name: str) -> None:
        """Deletes a record, if present.

        Args:
            name: The principal's name.
        """
        self.records.pop(name, None)


class Mirror:
    """A cipher that reverses bytes; enough to show sealing happened."""

    def encrypt(self, plain: bytes, context: bytes) -> bytes:
        """Seals bytes.

        Args:
            plain: The bytes.
            context: Ignored.

        Returns:
            The bytes reversed.
        """
        del context  # Unused: the fake binds nothing.
        return plain[::-1]

    def decrypt(self, blob: bytes, context: bytes) -> bytes:
        """Opens bytes.

        Args:
            blob: The sealed bytes.
            context: Ignored.

        Returns:
            The bytes reversed back.
        """
        del context  # Unused: the fake binds nothing.
        return blob[::-1]


def vault() -> vaults.Vault:
    """Builds a vault over the in-memory fakes.

    Returns:
        The vault.
    """
    return vaults.Vault(Memory(), Mirror())


def binding(name: str) -> values.Binding:
    """Binds a concept to a warehouse table.

    Args:
        name: The table's qualified name.

    Returns:
        The binding.
    """
    return values.Binding(source="warehouse", kind="table", name=name)


def concepts() -> list[values.Concept]:
    """Lists the concepts of the test bundle.

    Returns:
        A glossary term linking to the other concepts, two tables, a
        group-restricted term and the PAT metric.
    """
    human = (values.Event(by="human:cfo", at=NOW),)
    return [
        values.Concept(
            path="glossary/pat",
            kind="Reference",
            title="Profit after tax",
            body=(
                "See [the metric](/metrics/pat.md), [orders]"
                "(/bigquery/acme/sales/orders.md), [pay]"
                "(/bigquery/acme/hr/salaries.md) and [bonus](bonus.md).\n"
            ),
        ),
        values.Concept(
            path="glossary/bonus",
            kind="Reference",
            title="Bonus pool",
            body="Profit shared as bonus.\n",
            extensions={"x-groundwork-visibility": ["hr"]},
        ),
        values.Concept(
            path="bigquery/acme/sales/orders",
            kind="BigQuery Table",
            title="Orders",
            description="Every order, one row each.",
            binding=binding(ORDERS),
            verified=human,
        ),
        values.Concept(
            path="bigquery/acme/sales/legacy",
            kind="BigQuery Table",
            title="Orders (legacy notes)",
            binding=binding(ORDERS),
            status=values.Status.DRAFT,
        ),
        values.Concept(
            path="bigquery/acme/hr/salaries",
            kind="BigQuery Table",
            title="Salaries profit",
            binding=binding(SALARIES),
        ),
        values.Concept(
            path="metrics/pat",
            kind="Attested Computation",
            title="PAT (aggregate)",
            verified=human,
            extensions={
                "runtime": "bigquery",
                "parameters": [
                    {
                        "name": "entities",
                        "type": "array<string>",
                        "required": True,
                    },
                    {"name": "basis", "type": "string", "required": True},
                    {"name": "scale", "type": "int64", "default": 1},
                ],
                "computation": "pat.sql",
                "attester": {"resource": "pat.attest.sql"},
            },
        ),
    ]


def catalog(root: pathlib.Path) -> bundle.Bundle:
    """Writes the test bundle, with the metric's SQL beside it.

    Args:
        root: An empty folder.

    Returns:
        The bundle.
    """
    shelf = bundle.Bundle(root)
    shelf.publish(concepts())
    (root / "metrics" / "pat.sql").write_text(COMPUTATION, encoding="utf-8")
    (root / "metrics" / "pat.attest.sql").write_text(
        ATTESTER, encoding="utf-8"
    )
    return shelf


def toolbox(
    root: pathlib.Path,
    jobs: Jobs | None = None,
    issuer: Issuer | None = None,
    budget: budgets.Budget | None = None,
) -> tuple[tools.Tools, Platform, Logbook]:
    """Builds tools over the test bundle and fake platform.

    Ada's credentials may read the orders table only.

    Args:
        root: An empty folder for the bundle.
        jobs: Answers parameterized jobs; a passing one by default.
        issuer: Issues credentials; one that grants everyone by
            default.
        budget: The caps and the daily byte budget; by default five
            rows and the default budget, counted in memory.

    Returns:
        The tools, the platform and the logs source.
    """
    shelf = catalog(root)
    platform = Platform([(f"credentials:{ADA.name}", ORDERS)])
    warehouse = bigquery.Bigquery(
        "warehouse", Engine(None, platform), "acme", (), platform.connect
    )
    logbook = Logbook()
    sources: dict[str, seams.Source] = {
        "warehouse": parameters.Executor(warehouse, (jobs or Jobs()).submit),
        "logs": logbook,
    }
    issuer = issuer or Issuer()
    kit = tools.Tools(
        search.Search(shelf.load(), clock),
        shelf,
        sources,
        issuer,
        budget or budgets.Budget(values.Limits(rows=5)),
        access.Access(sources, issuer),
    )
    return kit, platform, logbook


class Ledger:
    """An in-memory claims store for spent authorization codes.

    Attributes:
        claims: Each claimed key with its expiry.
    """

    def __init__(self) -> None:
        """Creates an empty store."""
        self.claims: dict[str, float] = {}

    def claim(self, key: str, expiry: float) -> bool:
        """Records a key unless it is already recorded.

        Args:
            key: The code's identifier.
            expiry: When the code expires.

        Returns:
            True when this call recorded the key first.
        """
        if key in self.claims:
            return False
        self.claims[key] = expiry
        return True


class Identity:
    """A Cloud Identity that answers transitive group searches.

    Attributes:
        members: Each member's group emails.
        asked: The query and headers of each search.
    """

    def __init__(self, members: Mapping[str, Sequence[str]]) -> None:
        """Creates the service.

        Args:
            members: Each member's group emails.
        """
        self.members = dict(members)
        self.asked: list[tuple[str, Mapping[str, str]]] = []

    def get(self, url: str, **options: Any) -> Any:
        """Answers one search, as httpx.get would.

        Args:
            url: The searchTransitiveGroups URL.
            **options: The query parameters, headers and timeout.

        Returns:
            A response listing the member's groups.
        """
        assert url == directories.SEARCH
        query = options["params"]["query"]
        self.asked.append((query, options["headers"]))
        found = [
            {"groupKey": {"id": group}}
            for member, groups in self.members.items()
            if f"'{member}'" in query
            for group in groups
        ]
        return types.SimpleNamespace(
            status_code=200, json=lambda: {"memberships": found}
        )


def directory(members: Mapping[str, Sequence[str]]) -> directories.Directory:
    """Builds a directory over a fake Cloud Identity.

    Args:
        members: Each member's group emails.

    Returns:
        The directory, with credentials that are always valid.
    """
    badge = types.SimpleNamespace(valid=True, token="server")
    return directories.Directory(Identity(members).get, badge)


@dataclasses.dataclass(frozen=True, slots=True)
class Increment:
    """A stand-in for Firestore's atomic increment of a field.

    Attributes:
        value: The amount to add.
    """

    value: int


class Snapshot:
    """A fake Firestore document snapshot.

    Attributes:
        exists: True when the document exists.
        fields: The document's fields.
    """

    def __init__(self, fields: Mapping[str, Any] | None) -> None:
        """Creates the snapshot.

        Args:
            fields: The fields, or None for a missing document.
        """
        self.exists = fields is not None
        self.fields = dict(fields or {})

    def get(self, field: str) -> Any:
        """Reads one field.

        Args:
            field: The field's name.

        Returns:
            The field's value.
        """
        return self.fields[field]


class Document:
    """A fake Firestore document reference.

    Attributes:
        store: The collection it belongs to.
        name: The document's name.
    """

    def __init__(self, store: "Firestore", name: str) -> None:
        """Creates the reference.

        Args:
            store: The collection.
            name: The document's name.
        """
        self.store = store
        self.name = name

    def get(self) -> Snapshot:
        """Reads the document.

        Returns:
            Its snapshot.

        Raises:
            google.api_core.exceptions.GoogleAPICallError: The store
                is set to fail.
        """
        self.store.check()
        with self.store.lock:
            return Snapshot(self.store.documents.get(self.name))

    def set(self, fields: Mapping[str, Any], merge: bool = False) -> None:
        """Writes the document, applying increments atomically.

        Args:
            fields: The fields; an Increment adds to the field.
            merge: True to keep the fields not written.

        Raises:
            google.api_core.exceptions.GoogleAPICallError: The store
                is set to fail.
        """
        self.store.check()
        with self.store.lock:
            kept = self.store.documents.get(self.name, {}) if merge else {}
            written = dict(kept)
            for field, value in fields.items():
                if isinstance(value, Increment):
                    value = written.get(field, 0) + value.value
                written[field] = value
            self.store.documents[self.name] = written
            self.store.writes += 1


class Firestore:
    """A fake Firestore collection whose writes are atomic.

    Attributes:
        documents: Each document's fields, by name.
        lock: Makes each read and write atomic, as Firestore does.
        writes: How many writes were made.
        failure: The message every call fails with, if set.
    """

    def __init__(self) -> None:
        """Creates an empty collection."""
        self.documents: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        self.writes = 0
        self.failure = ""

    def document(self, name: str) -> Document:
        """Selects a document.

        Args:
            name: The document's name.

        Returns:
            Its reference.
        """
        return Document(self, name)

    def check(self) -> None:
        """Fails as Firestore would, when told to.

        Raises:
            google.api_core.exceptions.GoogleAPICallError: The store
                is set to fail.
        """
        if self.failure:
            unavailable: Any = exceptions.ServiceUnavailable
            raise unavailable(self.failure)

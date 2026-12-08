# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Fakes: an in-memory source and a scripted writer for build tests."""

import datetime
import json
import re
from collections.abc import Mapping, Sequence

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import fingerprints

NOW = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
LATER = datetime.datetime(2026, 12, 2, tzinfo=datetime.timezone.utc)
LISTED = re.compile(r"^- (\S+) \(", re.MULTILINE)


def clock() -> datetime.datetime:
    """Reads a fixed clock.

    Returns:
        The first of December 2026, in UTC.
    """
    return NOW


class Scribe:
    """A writer that answers every prompt with well-formed JSON.

    Attributes:
        name: The model identifier.
        prompts: Every prompt received, in order.
        schemas: The schema sent with each prompt.
        broken: Asset names whose prompts get a reply that is not
            JSON.
    """

    def __init__(self, broken: Sequence[str] = ()) -> None:
        """Creates the writer.

        Args:
            broken: Asset names whose prompts get a reply that is not
                JSON.
        """
        self.name = "gemini-x"
        self.prompts: list[str] = []
        self.schemas: list[Mapping[str, object] | None] = []
        self.broken = tuple(broken)

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Describes every column the prompt lists.

        Args:
            prompt: The prompt.
            schema: The schema the reply must match.

        Returns:
            A JSON object with a name numbered by the prompt, a
            description, tags and one line per listed column.
        """
        self.prompts.append(prompt)
        self.schemas.append(schema)
        if any(f"Asset: {name}\n" in prompt for name in self.broken):
            return "not json"
        columns = [
            {"name": name, "description": f"The {name} column."}
            for name in LISTED.findall(prompt)
        ]
        return json.dumps(
            {
                "name": f"Metric {len(self.prompts)}",
                "description": "Drafted text.",
                "tags": ["Sales", "sales", " orders "],
                "columns": columns,
            }
        )


class Warehouse:
    """An in-memory source whose profile answers from a script.

    Attributes:
        name: The configured source name.
        assets: The assets survey returns.
        broken: Claims each profile reports broken, by asset name.
        rows: The row count each profile reports, by asset name.
        failing: Asset names whose profile raises a Breach.
        calls: Every profile call, as (asset name, claims).
        error: An exception survey raises, if any.
    """

    def __init__(
        self,
        assets: Sequence[values.Asset],
        name: str = "warehouse",
        error: Exception | None = None,
    ) -> None:
        """Creates the source.

        Args:
            assets: The assets survey returns.
            name: The configured source name.
            error: An exception survey raises, if any.
        """
        self.name = name
        self.assets = list(assets)
        self.broken: dict[str, set[values.Claim]] = {}
        self.rows: dict[str, int] = {}
        self.failing: set[str] = set()
        self.calls: list[tuple[str, tuple[values.Claim, ...]]] = []
        self.error = error

    def survey(self) -> list[values.Asset]:
        """Lists the assets.

        Returns:
            The assets.

        Raises:
            Exception: The scripted survey error, when set.
        """
        if self.error is not None:
            raise self.error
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
        """Reports the scripted broken claims.

        Args:
            asset: The asset.
            claims: The claims to check.

        Returns:
            The profile.

        Raises:
            groundwork.core.errors.Breach: The asset is failing.
        """
        self.calls.append((asset.name, tuple(claims)))
        if asset.name in self.failing:
            raise errors.Breach("the byte cap would be exceeded")
        broken = self.broken.get(asset.name, set())
        return values.Profile(
            rows=self.rows.get(asset.name, 10),
            modified=None,
            broken=tuple(claim for claim in claims if claim in broken),
        )

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Grants every caller.

        Args:
            asset: The asset.
            credentials: The caller's credentials.

        Returns:
            True.
        """
        del asset, credentials
        return True

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Refuses every statement; builds never query.

        Args:
            statement: The statement.
            credentials: The caller's credentials.
            limits: The caps.

        Raises:
            groundwork.core.errors.Breach: Always.
        """
        del credentials, limits
        raise errors.Breach(f"builds never query: {statement}")


def column(
    name: str, kind: str = "INT64", key: bool = False, sensitive: bool = False
) -> values.Column:
    """Builds a column.

    Args:
        name: The column name.
        kind: The type name.
        key: Whether it is a declared key.
        sensitive: Whether it is sensitive.

    Returns:
        The column.
    """
    return values.Column(
        name=name,
        kind=kind,
        description=f"Declared {name}.",
        key=key,
        sensitive=sensitive,
    )


def sales() -> list[values.Asset]:
    """Builds a small sales dataset with one declared reference.

    Returns:
        Customers and orders; orders declares a reference from
        customer_id to customers.id.
    """
    customers = values.Asset(
        source="warehouse",
        name="acme.sales.customers",
        kind="table",
        columns=(
            column("id", key=True),
            column("email", "STRING", sensitive=True),
        ),
        description="Every customer.",
    )
    orders = values.Asset(
        source="warehouse",
        name="acme.sales.orders",
        kind="table",
        columns=(
            column("id", key=True),
            column("customer_id"),
            column("amount", "NUMERIC"),
        ),
        references=(
            values.Reference("customer_id", "acme.sales.customers", "id"),
        ),
    )
    return [customers, orders]

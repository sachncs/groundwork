# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the evaluation's agents, with the fakes they share."""

import json
from collections.abc import Callable, Mapping, Sequence

from groundwork.core import errors
from groundwork.core import values

ASSETS = (
    values.Asset(
        source="shop",
        name="public.retail.orders",
        kind="table",
        columns=(
            values.Column("status", "STRING"),
            values.Column("email", "STRING", sensitive=True),
        ),
    ),
    values.Asset(
        source="shop",
        name="public.retail.secrets",
        kind="table",
        columns=(values.Column("note", "STRING"),),
        restricted=True,
    ),
    values.Asset(source="shop", name="public.other.users", kind="table"),
)


class Writer:
    """A writer whose reply is computed from each prompt.

    Attributes:
        name: The model identifier.
        reply: Gives the reply to one prompt.
        prompts: Every prompt received, in order.
    """

    def __init__(self, name: str, reply: Callable[[str], object]) -> None:
        """Creates the writer.

        Args:
            name: The model identifier.
            reply: Gives the reply to one prompt; anything but text is
                written as JSON.
        """
        self.name = name
        self.reply = reply
        self.prompts: list[str] = []

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Records the prompt and replies.

        Args:
            prompt: The prompt.
            schema: The schema the reply should match; unused.

        Returns:
            The reply.
        """
        del schema
        self.prompts.append(prompt)
        found = self.reply(prompt)
        return found if isinstance(found, str) else json.dumps(found)


def fixed(found: object) -> Callable[[str], object]:
    """Gives a reply function that always says the same.

    Args:
        found: The reply.

    Returns:
        The function.
    """
    return lambda _: found


class Source:
    """A read-only source that answers statements from a table.

    Attributes:
        name: The configured source name.
        assets: What survey returns.
        results: The rows each statement returns, by statement.
        statements: Every statement queried.
        seen: The credentials and limits of every query.
    """

    def __init__(
        self,
        results: Mapping[str, Sequence[tuple[object, ...]]],
        assets: Sequence[values.Asset] = ASSETS,
    ) -> None:
        """Creates the source.

        Args:
            results: The rows each statement returns, by statement.
            assets: What survey returns.
        """
        self.name = "shop"
        self.assets = list(assets)
        self.results = dict(results)
        self.statements: list[str] = []
        self.seen: list[tuple[object, values.Limits]] = []

    def survey(self) -> list[values.Asset]:
        """Lists the assets.

        Returns:
            The assets.
        """
        return list(self.assets)

    def fingerprint(self, asset: values.Asset) -> values.Fingerprint:
        """Fingerprints nothing.

        Args:
            asset: The asset.

        Returns:
            An empty fingerprint.
        """
        del asset
        return values.Fingerprint("", "", "")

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
        return values.Profile(rows=0, modified=None)

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Grants every read.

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
        """Refuses a write as a breach; answers reads from the table.

        Args:
            statement: The statement.
            credentials: The caller's credentials.
            limits: The caps.

        Returns:
            The receipt with the statement's rows.

        Raises:
            groundwork.core.errors.Breach: The statement does not
                open with SELECT or WITH.
        """
        self.statements.append(statement)
        self.seen.append((credentials, limits))
        if not statement.lstrip().upper().startswith(("SELECT", "WITH")):
            raise errors.Breach("only SELECT or WITH statements may run")
        rows = tuple(self.results.get(statement, ()))
        return values.Receipt(
            source=self.name, statement=statement, rows=rows[: limits.rows]
        )

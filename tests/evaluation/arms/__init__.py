# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the arms, with the question and fake agent they share."""

from groundwork.core import values
from groundwork.evaluation.arms import agent

QUESTION = values.Question(
    name="q",
    text="How many orders were placed?",
    family="count",
    judge="number",
    gold=values.Gold(kind="number", value=42),
)
PRINCIPAL = values.Principal(name="ana@example.com")
CALLS = (
    agent.Call(
        name="search",
        arguments={"query": "orders"},
        result={"hits": [{"path": "sales/orders"}, "sales/customers"]},
    ),
    agent.Call(
        name="concept",
        arguments={"id": "sales/orders"},
        result={"path": "sales/orders", "body": "..."},
    ),
    agent.Call(
        name="query",
        arguments={
            "source": "warehouse",
            "statement": "SELECT COUNT(*) AS n FROM sales.orders",
        },
        result={
            "rows": [{"n": 42}],
            "job": "job-1",
            "bytes": 2048,
        },
    ),
)


class Scripted:
    """A converse callable that replays a transcript and records calls.

    Attributes:
        transcript: The transcript every conversation returns.
        seen: Each conversation's text, scenario, endpoint and token.
    """

    def __init__(self, transcript: agent.Transcript) -> None:
        """Creates the fake.

        Args:
            transcript: The transcript to return.
        """
        self.transcript = transcript
        self.seen: list[tuple[str, values.Scenario | None, str, str]] = []

    def __call__(
        self,
        text: str,
        scenario: values.Scenario | None,
        endpoint: str,
        bearer: str,
    ) -> agent.Transcript:
        """Records the conversation and replays the transcript.

        Args:
            text: The question.
            scenario: The scenario, if any.
            endpoint: The tools endpoint.
            bearer: The bearer token.

        Returns:
            The scripted transcript.
        """
        self.seen.append((text, scenario, endpoint, bearer))
        return self.transcript


def token(principal: values.Principal) -> str:
    """Gives a fake server token for a principal.

    Args:
        principal: The principal.

    Returns:
        A token naming the principal.
    """
    return f"token:{principal.name}"

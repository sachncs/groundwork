# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the managed arm and its Conversational Analytics client."""

import types
from collections.abc import Mapping
from typing import Any

from groundwork.core import values
from groundwork.evaluation.arms import managed
from tests.conformance import arms
from tests.evaluation.arms import PRINCIPAL
from tests.evaluation.arms import QUESTION


def test_conformance() -> None:
    """The managed arm honours the Arm contract with a fake client."""
    asked: list[tuple[str, values.Principal]] = []

    def client(text: str, principal: values.Principal) -> Mapping[str, object]:
        """Answers like the managed agent would.

        Args:
            text: The question.
            principal: The caller.

        Returns:
            A reply with text, rows and the generated SQL.
        """
        asked.append((text, principal))
        return {
            "text": "There were 42 orders.",
            "rows": [{"n": 42}],
            "statement": "SELECT COUNT(*) AS n FROM orders",
            "job": "j1",
            "bytes": 10,
        }

    subject = managed.Managed(client)
    arms.verify(subject, QUESTION, PRINCIPAL)
    answer = subject.answer(QUESTION, PRINCIPAL)
    assert subject.name == "managed"
    assert asked[0] == (QUESTION.text, PRINCIPAL)
    assert answer.receipts == (
        values.Receipt(
            source="managed",
            statement="SELECT COUNT(*) AS n FROM orders",
            job="j1",
            bytes=10,
            columns=("n",),
            rows=((42,),),
        ),
    )
    assert answer.numbers == (42.0,) and not answer.concepts


def test_read() -> None:
    """Refusals, denials and replies without rows read correctly."""
    refused = managed.read({"text": "I cannot answer that."})
    assert refused.refused and not refused.receipts
    assert refused.statement is None
    denied = managed.read({"text": "No access.", "denied": True})
    assert denied.denied and not denied.refused


class Fields(types.SimpleNamespace):
    """A fake proto message that reports which fields are set."""

    def __contains__(self, name: object) -> bool:
        """Reports whether a field is set.

        Args:
            name: The field's name.

        Returns:
            True when the field is set.
        """
        return name in vars(self)


def library(requests: list[Any]) -> types.SimpleNamespace:
    """Builds a fake geminidataanalytics library.

    Args:
        requests: Collects each chat request and its credentials.

    Returns:
        The fake module.
    """

    class Service:
        """A fake DataChatServiceClient.

        Attributes:
            credentials: The credentials it was built with.
        """

        def __init__(self, credentials: object) -> None:
            """Creates the fake.

            Args:
                credentials: The caller's credentials.
            """
            self.credentials = credentials

        def chat(self, request: Any) -> list[Any]:
            """Replies with text, then SQL and a result.

            Args:
                request: The chat request.

            Returns:
                The streamed replies.
            """
            requests.append((request, self.credentials))
            schema = types.SimpleNamespace(
                fields=[types.SimpleNamespace(name="n")]
            )
            result = types.SimpleNamespace(data=[{"n": 42}], schema=schema)
            sql = Fields(data=types.SimpleNamespace(generated_sql="SELECT n"))
            rows = Fields(data=types.SimpleNamespace(result=result))
            empty = Fields(data=types.SimpleNamespace(result=None))
            return [
                types.SimpleNamespace(
                    system_message=Fields(
                        text=types.SimpleNamespace(
                            parts=["There were ", "42."]
                        )
                    )
                ),
                types.SimpleNamespace(system_message=sql),
                types.SimpleNamespace(system_message=rows),
                types.SimpleNamespace(system_message=empty),
            ]

    return types.SimpleNamespace(
        DataChatServiceClient=Service,
        ChatRequest=dict,
        Message=dict,
        UserMessage=dict,
        DataAgentContext=dict,
    )


def test_analytics() -> None:
    """The default client chats with the data agent as the principal."""
    requests: list[Any] = []
    loaded: list[str] = []

    def load(name: str) -> Any:
        """Loads the fake library.

        Args:
            name: The module's name.

        Returns:
            The fake library.
        """
        loaded.append(name)
        return library(requests)

    client = managed.Analytics(
        "projects/p/locations/global",
        "sales",
        lambda principal: f"creds:{principal.name}",
        load,
    )
    reply = client("How many orders?", PRINCIPAL)
    assert loaded == ["google.cloud.geminidataanalytics"]
    assert reply == {
        "statement": "SELECT n",
        "columns": ["n"],
        "rows": [[42]],
        "text": "There were 42.",
    }
    request, credentials = requests[0]
    assert credentials == "creds:ana@example.com"
    assert request["parent"] == "projects/p/locations/global"
    assert request["data_agent_context"] == {
        "data_agent": "projects/p/locations/global/dataAgents/sales"
    }
    assert request["messages"] == [
        {"user_message": {"text": "How many orders?"}}
    ]
    answer = managed.Managed(client).answer(QUESTION, PRINCIPAL)
    assert answer.receipts[0].rows == ((42,),)

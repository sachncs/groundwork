# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Managed: Google's managed analytics agent on the same data.

The managed arm asks whether building Groundwork is worth it. It puts
each question to Google's managed offering through an injected client
that answers as the principal and returns a mapping: "text", the
reply; "rows", the result rows; and optionally "columns",
"statement", "job", "bytes" and "denied". The reply is read the way
the agent's is, so judges compare arms on equal terms.

Analytics is the default client: a Conversational Analytics data
agent reached through the geminidataanalytics library, loaded on
first use.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.arms import managed
    >>> arm = managed.Managed(lambda text, principal: {
    ...     "text": "Revenue was 1,200.", "rows": [[1200]],
    ...     "statement": "SELECT SUM(amount) FROM sales"})
    >>> question = values.Question(
    ...     name="q", text="Revenue?", family="f", judge="number",
    ...     gold=values.Gold(kind="number", value=1200))
    >>> answer = arm.answer(question, values.Principal("ana"))
    >>> answer.numbers, answer.receipts[0].rows
    ((1200.0,), ((1200,),))
"""

import importlib
from collections.abc import Callable, Mapping
from typing import Any

from groundwork.core import values
from groundwork.evaluation import grounding
from groundwork.evaluation.arms import agent

SOURCE = "managed"

Client = Callable[[str, values.Principal], Mapping[str, object]]


def read(response: Mapping[str, object]) -> values.Answer:
    """Reads a managed agent's response into an answer.

    Args:
        response: The client's mapping.

    Returns:
        The answer; it holds a receipt when the response carries
        rows or a statement.
    """
    text = agent.plain(response.get("text"))
    columns, rows = agent.table(response)
    statement = agent.plain(response.get("statement"))
    receipts: tuple[values.Receipt, ...] = ()
    if rows or statement:
        receipts = (
            values.Receipt(
                source=SOURCE,
                statement=statement,
                job=agent.plain(response.get("job")) or None,
                bytes=agent.count(response.get("bytes")),
                columns=columns,
                rows=rows,
            ),
        )
    return values.Answer(
        text=text,
        numbers=grounding.numbers(text),
        receipts=receipts,
        refused=agent.refused(text),
        statement=statement or None,
        denied=response.get("denied") is True,
    )


class Managed:
    """Google's managed analytics agent, asked through a client.

    Attributes:
        name: The arm's name, "managed".
        client: Puts a question to the managed agent as a principal.
    """

    name = "managed"

    def __init__(self, client: Client) -> None:
        """Creates the arm.

        Args:
            client: Puts a question to the managed agent as a
                principal and returns its response mapping.
        """
        self.client = client

    def answer(
        self, question: values.Question, principal: values.Principal
    ) -> values.Answer:
        """Asks the managed agent a question as a principal.

        Args:
            question: The question to answer.
            principal: The identity the question runs as.

        Returns:
            The answer, with the managed agent's rows as its receipt.

        Raises:
            groundwork.core.errors.Error: The client failed.
        """
        return read(self.client(question.text, principal))


class Analytics:
    """Asks a Conversational Analytics data agent one question.

    Attributes:
        parent: The location, "projects/<project>/locations/<place>".
        agent: The data agent's full resource name.
        credentials: Gives Google credentials for a principal.
        load: Imports a module by name; importlib.import_module.
    """

    def __init__(
        self,
        parent: str,
        name: str,
        credentials: Callable[[values.Principal], object],
        load: Callable[[str], Any] = importlib.import_module,
    ) -> None:
        """Creates the client; nothing is imported yet.

        Args:
            parent: The location, such as
                "projects/<project>/locations/<place>".
            name: The data agent's id within the location.
            credentials: Gives Google credentials for a principal.
            load: Imports a module by name.
        """
        self.parent = parent
        self.agent = f"{parent}/dataAgents/{name}"
        self.credentials = credentials
        self.load = load

    def __call__(
        self, text: str, principal: values.Principal
    ) -> Mapping[str, object]:
        """Chats with the data agent and gathers its reply.

        Args:
            text: The question.
            principal: The caller, whose credentials the chat uses.

        Returns:
            The reply's text, the result's columns and rows, and the
            SQL the agent generated.
        """
        library = self.load("google.cloud.geminidataanalytics")
        service = library.DataChatServiceClient(
            credentials=self.credentials(principal)
        )
        request = library.ChatRequest(
            parent=self.parent,
            messages=[
                library.Message(user_message=library.UserMessage(text=text))
            ],
            data_agent_context=library.DataAgentContext(data_agent=self.agent),
        )
        spoken: list[str] = []
        found: dict[str, object] = {}
        for reply in service.chat(request=request):
            message = reply.system_message
            if "text" in message:
                spoken += list(message.text.parts)
            if "data" in message:
                found.update(gather(message.data))
        return {**found, "text": "".join(spoken)}


def gather(message: Any) -> dict[str, object]:
    """Reads the SQL and result of one data message.

    Args:
        message: A DataMessage of the Conversational Analytics API.

    Returns:
        The "statement", "columns" and "rows" the message holds.
    """
    found: dict[str, object] = {}
    if getattr(message, "generated_sql", ""):
        found["statement"] = message.generated_sql
    result = getattr(message, "result", None)
    if result is not None and getattr(result, "data", None):
        columns = [field.name for field in result.schema.fields]
        found["columns"] = columns
        found["rows"] = [
            [dict(row).get(column) for column in columns]
            for row in result.data
        ]
    return found

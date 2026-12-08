# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Full: the product, the agent with Groundwork over the whole bundle.

The full arm gives the agent the Groundwork MCP server serving the
complete bundle: descriptions, tags, glossary, metrics and joins. The
agent calls the server as the question's principal, using the server
token of that principal's test identity, so access is exactly what
that identity would get in production.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.arms import agent, full
    >>> seen = []
    >>> def converse(text, scenario, endpoint, token):
    ...     seen.append((endpoint, token))
    ...     return agent.Transcript(text="Seven.")
    >>> arm = full.Full(agent.Agent(converse), "http://mcp/full",
    ...                 lambda principal: f"token-{principal.name}")
    >>> question = values.Question(
    ...     name="q", text="How many?", family="f", judge="number",
    ...     gold=values.Gold(kind="number", value=7))
    >>> arm.answer(question, values.Principal("ana")).text
    'Seven.'
    >>> seen
    [('http://mcp/full', 'token-ana')]
"""

from collections.abc import Callable

from groundwork.core import values
from groundwork.evaluation.arms import agent


class Full:
    """The agent with the Groundwork tools over the full bundle.

    Attributes:
        name: The arm's name, "full".
        agent: The subject agent.
        endpoint: The URL of the MCP server serving the full bundle.
        tokens: Gives the server token for a principal's identity.
    """

    name = "full"

    def __init__(
        self,
        subject: agent.Agent,
        endpoint: str,
        tokens: Callable[[values.Principal], str],
    ) -> None:
        """Creates the arm.

        Args:
            subject: The subject agent.
            endpoint: The URL of the MCP server over the full bundle.
            tokens: Gives the server token for a principal's test
                identity.
        """
        self.agent = subject
        self.endpoint = endpoint
        self.tokens = tokens

    def answer(
        self, question: values.Question, principal: values.Principal
    ) -> values.Answer:
        """Answers a question as a principal through the full bundle.

        Args:
            question: The question to answer.
            principal: The identity the question runs as.

        Returns:
            The answer, with every receipt and concept consulted.

        Raises:
            groundwork.core.errors.Error: The conversation failed.
        """
        token = self.tokens(principal)
        return self.agent.answer(question, self.endpoint, token)

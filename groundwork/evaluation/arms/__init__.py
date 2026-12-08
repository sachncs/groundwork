# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Arms: the variants of the system an evaluation compares.

Each arm satisfies groundwork.core.seams.Arm. Full and Stripped give
the same agent the same Groundwork tools and differ only in the bundle
the server reads: the full one, or one stripped of its meaning layer.
Managed asks Google's managed analytics agent on the same data. The
agent module reads transcripts into answers, and the adk module is
the one adapter that runs a real ADK agent.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.arms import agent, full
    >>> def converse(text, scenario, endpoint, token):
    ...     return agent.Transcript(text="Not available from these"
    ...                                  " sources.")
    >>> arm = full.Full(agent.Agent(converse), "http://mcp/full",
    ...                 lambda principal: "token")
    >>> question = values.Question(
    ...     name="q", text="PAT in 1990?", family="f", judge="refusal",
    ...     gold=values.Gold(kind="outcome", value=None))
    >>> arm.answer(question, values.Principal("ana")).refused
    True
"""

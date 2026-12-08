# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the full arm."""

from groundwork.core import seams
from groundwork.evaluation.arms import agent
from groundwork.evaluation.arms import full
from tests.conformance import arms
from tests.evaluation.arms import CALLS
from tests.evaluation.arms import PRINCIPAL
from tests.evaluation.arms import QUESTION
from tests.evaluation.arms import Scripted
from tests.evaluation.arms import token


def test_conformance() -> None:
    """The full arm honours the Arm contract with a fake agent."""
    fake = Scripted(agent.Transcript("There were 42 orders.", CALLS))
    subject = full.Full(agent.Agent(fake), "http://mcp/full", token)
    arms.verify(subject, QUESTION, PRINCIPAL)
    assert isinstance(subject, seams.Arm)


def test_identity() -> None:
    """The agent reaches the full server with the principal's token."""
    fake = Scripted(agent.Transcript("There were 42 orders.", CALLS))
    subject = full.Full(agent.Agent(fake), "http://mcp/full", token)
    answer = subject.answer(QUESTION, PRINCIPAL)
    assert subject.name == "full"
    assert fake.seen == [
        (QUESTION.text, None, "http://mcp/full", "token:ana@example.com")
    ]
    assert answer.receipts[0].job == "job-1"

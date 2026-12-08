# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Arm must honour."""

from groundwork.core import seams
from groundwork.core import values


def verify(
    subject: seams.Arm,
    question: values.Question,
    principal: values.Principal,
) -> None:
    """Asserts that an arm answers and records what it consulted.

    Args:
        subject: The arm under test.
        question: A question the arm's fake agent can answer.
        principal: The identity to answer as.
    """
    assert isinstance(subject, seams.Arm)
    answer = subject.answer(question, principal)
    assert isinstance(answer, values.Answer)
    assert answer.refused or answer.text
    for receipt in answer.receipts:
        assert isinstance(receipt, values.Receipt)

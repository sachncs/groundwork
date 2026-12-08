# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Credentials mode must honour."""

from groundwork.core import seams
from groundwork.core import values

WRITE = frozenset(
    {
        "https://www.googleapis.com/auth/bigquery",
        "https://www.googleapis.com/auth/cloud-platform",
        "https://www.googleapis.com/auth/devstorage.read_write",
        "https://www.googleapis.com/auth/devstorage.full_control",
        "https://www.googleapis.com/auth/logging.admin",
        "https://www.googleapis.com/auth/logging.write",
    }
)


def verify(
    subject: seams.Credentials,
    first: values.Principal,
    second: values.Principal,
) -> None:
    """Asserts read-only scopes and no sharing between principals.

    Args:
        subject: The mode under test.
        first: A principal the mode can serve.
        second: Another principal the mode can serve.
    """
    assert isinstance(subject, seams.Credentials)
    one = subject.issue(first)
    two = subject.issue(second)
    for issued in (one, two):
        scopes = set(getattr(issued, "scopes", None) or ())
        assert not scopes & WRITE, f"write scope issued: {scopes & WRITE}"
    if subject.name != "service":
        assert one is not two, "principals must not share credentials"

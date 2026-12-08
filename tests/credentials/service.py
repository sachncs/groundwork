# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: service mode issues the shared read-only credentials."""

from typing import Any

import google.auth

from groundwork.credentials import scopes
from groundwork.credentials import service
from groundwork.core import values
from tests.conformance import credentials as contract
from tests.credentials import fakes

ADA = values.Principal(name="ada@example.com")
BOB = values.Principal(name="bob@example.com")


def default(**kwargs: Any) -> tuple[fakes.Token, str]:
    """Stands in for google.auth.default.

    Args:
        **kwargs: The keyword arguments google.auth.default takes.

    Returns:
        New recorded credentials and a project.
    """
    return fakes.Token(**kwargs), "example"


def test_conformance() -> None:
    """Service mode honours the Credentials contract."""
    contract.verify(service.Service(default), ADA, BOB)


def test_scopes() -> None:
    """Only the read-only scopes are requested."""
    issued = service.Service(default).issue(ADA)
    assert isinstance(issued, fakes.Token)
    assert issued.kwargs == {"scopes": list(scopes.READONLY)}


def test_default() -> None:
    """By default the mode finds application default credentials."""
    assert service.Service().default is google.auth.default

# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: user mode builds credentials from the caller's own grant."""

import pytest
from google.oauth2 import credentials as oauth

from groundwork.core import errors
from groundwork.core import values
from groundwork.credentials import scopes
from groundwork.credentials import user
from groundwork.credentials import vault
from tests.conformance import credentials as contract
from tests.credentials import fakes

ADA = values.Principal(name="ada@example.com")
BOB = values.Principal(name="bob@example.com")


def keeper() -> vault.Vault:
    """Builds a vault holding tokens for Ada and Bob.

    Returns:
        The vault.
    """
    safe = vault.Vault(fakes.Memory(), fakes.Seal())
    safe.keep(ADA, "ada-refresh")
    safe.keep(BOB, "bob-refresh")
    return safe


def test_conformance() -> None:
    """User mode honours the Credentials contract."""
    contract.verify(user.User(keeper(), "id", "secret", fakes.Token), ADA, BOB)


def test_build() -> None:
    """Credentials carry the caller's token and read-only scopes."""
    issued = user.User(keeper(), "id", "secret", fakes.Token).issue(ADA)
    assert isinstance(issued, fakes.Token)
    assert issued.kwargs == {
        "token": None,
        "refresh_token": "ada-refresh",
        "client_id": "id",
        "client_secret": "secret",
        "token_uri": "https://oauth2.googleapis.com/token",
        "scopes": list(scopes.READONLY),
    }


def test_distinct() -> None:
    """Each principal, and each call, gets a distinct object."""
    mode = user.User(keeper(), "id", "secret")
    one, two, again = mode.issue(ADA), mode.issue(BOB), mode.issue(ADA)
    assert isinstance(one, oauth.Credentials)
    assert isinstance(two, oauth.Credentials)
    assert one is not two and one is not again
    assert one.refresh_token == "ada-refresh"
    assert two.refresh_token == "bob-refresh"
    assert set(one.scopes or ()) == set(scopes.READONLY)


def test_denial() -> None:
    """A caller who never granted access is denied."""
    mode = user.User(keeper(), "id", "secret", fakes.Token)
    with pytest.raises(errors.Denial):
        mode.issue(values.Principal(name="eve@example.com"))

# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: group mode impersonates the account of a caller's group."""

import google.auth
import pytest
from google.auth import credentials as auth
from google.auth import impersonated_credentials

from groundwork.core import errors
from groundwork.core import values
from groundwork.credentials import group
from groundwork.credentials import scopes
from tests.conformance import credentials as contract
from tests.credentials import fakes

ACCOUNTS = {
    "analysts": "analysts@example.iam.gserviceaccount.com",
    "finance": "finance@example.iam.gserviceaccount.com",
}
ADA = values.Principal(name="ada@example.com", groups=("analysts",))
BOB = values.Principal(
    name="bob@example.com", groups=("staff", "finance", "analysts")
)


def test_conformance() -> None:
    """Group mode honours the Credentials contract."""
    contract.verify(group.Group(ACCOUNTS, fakes.Token), ADA, BOB)


def test_first() -> None:
    """The first of the caller's groups with an account is used."""
    issued = group.Group(ACCOUNTS, fakes.Token).issue(BOB)
    assert isinstance(issued, fakes.Token)
    assert issued.kwargs == {
        "target_principal": ACCOUNTS["finance"],
        "target_scopes": list(scopes.READONLY),
        "lifetime": group.LIFETIME,
    }


def test_short() -> None:
    """Impersonated credentials live for minutes, not hours."""
    assert 0 < group.LIFETIME <= 900


def test_denial() -> None:
    """A caller without a mapped group is denied."""
    mode = group.Group(ACCOUNTS, fakes.Token)
    stranger = values.Principal(name="eve@example.com", groups=("staff",))
    with pytest.raises(errors.Denial):
        mode.issue(stranger)
    with pytest.raises(errors.Denial):
        mode.issue(values.Principal(name="eve@example.com"))


def test_assume(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default impersonates from the server's own credentials.

    Args:
        monkeypatch: Replaces google.auth.default.
    """
    server = auth.AnonymousCredentials()  # type: ignore[no-untyped-call]
    monkeypatch.setattr(google.auth, "default", lambda: (server, "x"))
    issued = group.Group(ACCOUNTS).issue(ADA)
    assert isinstance(issued, impersonated_credentials.Credentials)
    assert issued.signer_email == ACCOUNTS["analysts"]

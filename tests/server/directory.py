# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the directory lists a person's groups through Cloud Identity."""

import types
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from google.auth import exceptions

from groundwork.core import errors
from groundwork.server import directory
from tests.server import fakes

ADA = "ada@acme.com"


def test_groups() -> None:
    """Groups are searched transitively and reused for their life."""
    service = fakes.Identity({ADA: ("fin@acme.com", "all@acme.com")})
    moment = [0.0]
    badge = types.SimpleNamespace(valid=True, token="server")
    found = directory.Directory(service.get, badge, lambda: moment[0], 60.0)
    assert found.groups(ADA) == ("fin@acme.com", "all@acme.com")
    assert found.groups(ADA) == ("fin@acme.com", "all@acme.com")
    assert len(service.asked) == 1
    query, headers = service.asked[0]
    assert query == directory.query(ADA)
    assert f"member_key_id == '{ADA}'" in query and directory.LABEL in query
    assert headers == {"Authorization": "Bearer server"}
    moment[0] = 61.0
    assert found.groups("bob@acme.com") == ()
    found.groups(ADA)
    assert len(service.asked) == 3
    for malformed in ("o'neil@acme.com", "ada", "a@b@c", 'x"@y'):
        with pytest.raises(errors.Denial, match="malformed"):
            found.groups(malformed)


def test_pages() -> None:
    """Every page is read, and each group named once."""
    pages = {
        "": {
            "memberships": [
                {"groupKey": {"id": "a@acme.com"}},
                {"groupKey": {}},
                "junk",
            ],
            "nextPageToken": "two",
        },
        "two": {"memberships": [{"groupKey": {"id": "a@acme.com"}}]},
    }
    asked: list[str] = []

    def get(url: str, **options: Any) -> Any:
        """Serves one page.

        Args:
            url: The search URL.
            **options: The parameters, headers and timeout.

        Returns:
            The page the token names.
        """
        del url  # Unused: one endpoint.
        token = options["params"].get("pageToken", "")
        asked.append(token)
        return types.SimpleNamespace(
            status_code=200, json=lambda: pages[token]
        )

    badge = types.SimpleNamespace(valid=True, token="t")
    assert directory.Directory(get, badge).groups(ADA) == ("a@acme.com",)
    assert asked == ["", "two"]


def test_failures() -> None:
    """A failed lookup refuses the caller and is never reused."""
    calls: list[int] = []
    answers: list[Any] = [
        types.SimpleNamespace(status_code=403, json=dict),
        types.SimpleNamespace(status_code=200, json=lambda: []),
        httpx.ConnectError("down"),
        types.SimpleNamespace(
            status_code=200,
            json=lambda: {"memberships": [{"groupKey": {"id": "g@x.com"}}]},
        ),
    ]

    def get(url: str, **options: Any) -> Any:
        """Answers with the next canned answer.

        Args:
            url: The search URL.
            **options: The parameters, headers and timeout.

        Returns:
            The next answer.

        Raises:
            httpx.ConnectError: When that is the next answer.
        """
        del url, options  # Unused: the answers are canned.
        calls.append(1)
        answer = answers[len(calls) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    badge = types.SimpleNamespace(valid=True, token="t")
    found = directory.Directory(get, badge)
    for message in ("refused", "refused", "did not answer"):
        with pytest.raises(errors.Denial, match=message):
            found.groups(ADA)
    assert found.groups(ADA) == ("g@x.com",)


class Badge:
    """Credentials that refresh once, as google-auth's do.

    Attributes:
        valid: True once refreshed.
        token: The access token, once refreshed.
        fail: True to fail every refresh.
    """

    def __init__(self, fail: bool = False) -> None:
        """Creates expired credentials.

        Args:
            fail: True to fail every refresh.
        """
        self.valid = False
        self.token = ""
        self.fail = fail

    def refresh(self, request: object) -> None:
        """Refreshes the token.

        Args:
            request: google-auth's transport request.

        Raises:
            google.auth.exceptions.RefreshError: When told to fail.
        """
        assert callable(request)
        if self.fail:
            failure: Callable[[str], Exception] = exceptions.RefreshError
            raise failure("no metadata server")
        self.valid = True
        self.token = "fresh"


def test_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server's own credentials are read lazily and refreshed.

    Args:
        monkeypatch: Replaces google.auth.default.
    """
    badge = Badge()
    scopes: list[object] = []

    def default(**options: Any) -> tuple[Badge, str]:
        """Stands in for application default credentials.

        Args:
            **options: The scopes asked for.

        Returns:
            The credentials and a project.
        """
        scopes.append(options["scopes"])
        return badge, "acme"

    monkeypatch.setattr("google.auth.default", default)
    found = directory.Directory(fakes.Identity({}).get)
    assert found.credentials is None
    assert found.authorization() == "Bearer fresh"
    assert found.authorization() == "Bearer fresh"
    assert scopes == [[directory.SCOPE]]
    broken = directory.Directory(fakes.Identity({}).get, Badge(fail=True))
    with pytest.raises(errors.Denial, match="did not answer"):
        broken.groups(ADA)

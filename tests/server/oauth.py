# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: the delegated OAuth flow and this server's own tokens."""

import dataclasses
import types
import urllib.parse
from typing import Any

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.credentials import scopes
from groundwork.server import oauth
from groundwork.server import tokens
from tests.server import fakes

URL = "https://mcp.example.com"
AUDIENCE = URL + "/mcp"
SECRET = "s" * 32
ADA = values.Principal(name="ada@example.com", groups=("finance",))
CLIENT = "http://127.0.0.1:8765/callback"
VERIFIER = "a" * 50


class Tick:
    """A clock the test moves by hand.

    Attributes:
        now: The current time in seconds since the epoch.
    """

    def __init__(self) -> None:
        """Starts the clock at a fixed moment."""
        self.now = 1_800_000_000.0

    def read(self) -> float:
        """Reads the clock.

        Returns:
            The current time.
        """
        return self.now


class Exchange:
    """Answers Google code exchanges with a canned grant.

    Attributes:
        grant: What every exchange returns, or None to refuse.
        calls: Each code with the redirect it was sent with.
    """

    def __init__(self, grant: oauth.Grant | None) -> None:
        """Creates the exchange.

        Args:
            grant: What every exchange returns, or None to refuse.
        """
        self.grant = grant
        self.calls: list[tuple[str, str]] = []

    def exchange(self, code: str, redirect: str) -> oauth.Grant:
        """Trades a code.

        Args:
            code: The Google code.
            redirect: The callback URL.

        Returns:
            The grant.

        Raises:
            groundwork.core.errors.Denial: No grant is configured.
        """
        self.calls.append((code, redirect))
        if self.grant is None:
            raise errors.Denial("refused")
        return self.grant


def setup(
    grant: oauth.Grant | None = oauth.Grant(ADA.name, "refresh-1"),
) -> tuple[oauth.Authority, Tick, Exchange, Any]:
    """Builds an authority over fakes.

    Args:
        grant: What Google returns for a code.

    Returns:
        The authority, its clock, its exchange and its vault.
    """
    tick = Tick()
    exchange = Exchange(grant)
    vault = fakes.vault()
    authority = oauth.Authority(
        oauth.Config(url=URL, secret=SECRET, client="google-client"),
        vault,
        exchange.exchange,
        tick.read,
        lambda email: ("finance",) if email == ADA.name else (),
    )
    return authority, tick, exchange, vault


def query(location: str | None) -> dict[str, str]:
    """Reads the query parameters of a redirect.

    Args:
        location: The redirect URL.

    Returns:
        The parameters.
    """
    assert location is not None
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))


def request(**changes: str) -> dict[str, str]:
    """Builds a valid authorization request, with changes.

    Args:
        **changes: Parameters to replace or add.

    Returns:
        The parameters.
    """
    fields = {
        "response_type": "code",
        "client_id": "claude",
        "redirect_uri": CLIENT,
        "state": "xyz",
        "code_challenge": oauth.challenge(VERIFIER),
        "code_challenge_method": "S256",
        "resource": AUDIENCE,
    }
    fields.update(changes)
    return fields


def test_jwt() -> None:
    """Issued tokens validate, carry the caller and expire within 1h."""
    authority, tick, _, _ = setup()
    token = authority.issue(ADA)
    assert authority.validate(token) == ADA
    claims = tokens.verify(token, SECRET.encode())
    assert claims["aud"] == AUDIENCE and claims["iss"] == URL
    assert claims["sub"] == ADA.name
    assert claims["exp"] == claims["iat"] + 3600  # type: ignore[operator]
    tick.now += 3599
    assert authority.validate(token).name == ADA.name
    tick.now += 1
    with pytest.raises(errors.Denial, match="invalid token"):
        authority.validate(token)


def test_audience() -> None:
    """Tokens for another audience, issuer or use are refused."""
    authority, tick, _, _ = setup()
    key = SECRET.encode()
    now = int(tick.now)
    shared = {"sub": ADA.name, "iat": now, "exp": now + 60, "use": "access"}
    cases = (
        {**shared, "iss": URL, "aud": "https://other.example.com/mcp"},
        {**shared, "iss": "https://other.example.com", "aud": AUDIENCE},
        {**shared, "iss": URL, "aud": AUDIENCE, "use": "code"},
        {**shared, "iss": URL, "aud": AUDIENCE, "exp": "never"},
        {**shared, "iss": URL, "aud": AUDIENCE, "exp": True},
        {**shared, "iss": URL, "aud": AUDIENCE, "sub": ""},
    )
    for claims in cases:
        with pytest.raises(errors.Denial, match="invalid token"):
            authority.validate(tokens.sign(claims, key))
    state = authority.sign("state", 60, {"sub": ADA.name})
    with pytest.raises(errors.Denial):
        authority.validate(state)
    good = tokens.sign(
        {**shared, "iss": URL, "aud": AUDIENCE, "groups": "x"}, key
    )
    assert not authority.validate(good).groups


def test_tampered() -> None:
    """A token altered after signing is refused."""
    authority, _, _, _ = setup()
    head, body, signature = authority.issue(ADA).split(".")
    claims = tokens.segment(body)
    claims["sub"] = "eve@example.com"
    forged = f"{head}.{tokens.serialize(claims)}.{signature}"
    with pytest.raises(errors.Denial):
        authority.validate(forged)
    other = dataclasses.replace(authority.config, secret="t" * 32)
    stranger = oauth.Authority(other, None, None, authority.clock)
    with pytest.raises(errors.Denial):
        authority.validate(stranger.issue(ADA))


def test_foreign() -> None:
    """Raw Google access and ID tokens are refused."""
    authority, tick, _, _ = setup()
    google = ".".join(
        (
            tokens.serialize({"alg": "RS256", "kid": "k", "typ": "JWT"}),
            tokens.serialize(
                {
                    "iss": "https://accounts.google.com",
                    "aud": AUDIENCE,
                    "sub": "1",
                    "email": ADA.name,
                    "exp": int(tick.now) + 60,
                }
            ),
            tokens.encode(b"rsa-signature"),
        )
    )
    for token in (google, "ya29.a0AfH6SMBopaque", "", "not a token"):
        with pytest.raises(errors.Denial):
            authority.validate(token)


def test_config() -> None:
    """Weak secrets, long lifetimes and plain HTTP are refused."""
    good = oauth.Config(url=URL, secret=SECRET, client="c")
    for change in (
        {"secret": "short"},
        {"lifetime": 3601},
        {"lifetime": 0},
        {"url": "http://mcp.example.com"},
    ):
        with pytest.raises(errors.Invalid):
            oauth.Authority(dataclasses.replace(good, **change), None, None)
    local = dataclasses.replace(good, url="http://localhost:8000")
    assert oauth.Authority(local, None, None).audience == (
        "http://localhost:8000/mcp"
    )
    assert not oauth.nobody(ADA.name)


def test_metadata() -> None:
    """Protected resource and server metadata name this server."""
    authority, _, _, _ = setup()
    assert authority.resource() == {
        "resource": AUDIENCE,
        "authorization_servers": [URL],
        "bearer_methods_supported": ["header"],
    }
    metadata = authority.metadata()
    assert metadata["issuer"] == URL
    assert metadata["authorization_endpoint"] == URL + "/authorize"
    assert metadata["token_endpoint"] == URL + "/token"
    assert metadata["code_challenge_methods_supported"] == ["S256"]


def test_authorize() -> None:
    """Authorize sends the user to Google for offline reading."""
    authority, _, _, _ = setup()
    reply = authority.authorize(request())
    assert reply.status == 302 and reply.location is not None
    assert reply.location.startswith(oauth.SIGNIN + "?")
    google = query(reply.location)
    assert google["client_id"] == "google-client"
    assert google["redirect_uri"] == URL + "/callback"
    assert google["access_type"] == "offline"
    assert google["prompt"] == "consent"
    assert google["scope"].split() == ["openid", "email", *scopes.READONLY]
    pending = authority.read(google["state"], "state")
    assert pending["redirect"] == CLIENT and pending["state"] == "xyz"
    with pytest.raises(errors.Denial):
        authority.validate(google["state"])


def test_refusals() -> None:
    """Bad authorization requests are refused, by redirect when safe."""
    authority, _, _, _ = setup()
    for fields in (
        request(redirect_uri="https://evil.example.com/cb"),
        request(client_id=""),
    ):
        reply = authority.authorize(fields)
        assert reply.status == 400 and reply.body["error"] == "invalid_request"
    cases = (
        (request(response_type="token"), "unsupported_response_type"),
        (request(code_challenge=""), "invalid_request"),
        (request(code_challenge_method="plain"), "invalid_request"),
        (request(resource="https://other.example.com/mcp"), "invalid_target"),
    )
    for fields, code in cases:
        reply = authority.authorize(fields)
        assert reply.location is not None
        assert reply.location.startswith(CLIENT + "?")
        assert query(reply.location) == {"error": code, "state": "xyz"}
    fields = request(response_type="token")
    del fields["state"]
    assert query(authority.authorize(fields).location) == {
        "error": "unsupported_response_type"
    }
    allowed = dataclasses.replace(
        authority.config, redirects=("https://claude.ai/api/callback",)
    )
    listed = oauth.Authority(allowed, None, None)
    assert listed.allowed("https://claude.ai/api/callback")
    assert listed.allowed("http://[::1]:9/cb")
    assert not listed.allowed("https://localhost/cb")


def signin(authority: oauth.Authority, **changes: str) -> oauth.Reply:
    """Runs authorize and Google's redirect back to the callback.

    Args:
        authority: The authority.
        **changes: Changes to the authorization request.

    Returns:
        The callback's reply.
    """
    google = query(authority.authorize(request(**changes)).location)
    return authority.callback(
        {"code": "google-code", "state": google["state"]}
    )


def test_callback() -> None:
    """The callback keeps the refresh token and returns a code."""
    authority, _, exchange, vault = setup()
    reply = signin(authority)
    assert exchange.calls == [("google-code", URL + "/callback")]
    assert vault.fetch(ADA) == "refresh-1"
    assert vault.store.records[ADA.name] == b"refresh-1"[::-1]
    answer = query(reply.location)
    assert reply.location is not None and reply.location.startswith(CLIENT)
    assert answer["state"] == "xyz"
    with pytest.raises(errors.Denial):
        authority.validate(answer["code"])
    reply = authority.token(
        {
            "grant_type": "authorization_code",
            "code": answer["code"],
            "redirect_uri": CLIENT,
            "client_id": "claude",
            "code_verifier": VERIFIER,
        }
    )
    assert reply.status == 200
    assert reply.body["token_type"] == "Bearer"
    assert reply.body["expires_in"] == 3600
    assert authority.validate(str(reply.body["access_token"])) == ADA
    renewed = authority.token(
        {
            "grant_type": "refresh_token",
            "refresh_token": str(reply.body["refresh_token"]),
        }
    )
    assert authority.validate(str(renewed.body["access_token"])) == ADA
    vault.revoke(ADA)
    revoked = authority.token(
        {
            "grant_type": "refresh_token",
            "refresh_token": str(reply.body["refresh_token"]),
        }
    )
    assert revoked.status == 400 and revoked.body["error"] == "invalid_grant"


def test_redeem() -> None:
    """A code is refused with the wrong verifier, client or redirect."""
    authority, _, _, _ = setup()
    code = query(signin(authority, state="").location)["code"]
    good = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": CLIENT,
        "code_verifier": VERIFIER,
    }
    for change in (
        {"code_verifier": "b" * 50},
        {"code_verifier": ""},
        {"client_id": "other"},
        {"redirect_uri": "http://127.0.0.1:1/cb"},
        {"code": authority.issue(ADA)},
    ):
        reply = authority.token({**good, **change})
        assert reply.status == 400 and reply.body["error"] == "invalid_grant"
    assert authority.token(good).status == 200
    wrong = authority.token({"grant_type": "password"})
    assert wrong.body["error"] == "unsupported_grant_type"


def test_failures() -> None:
    """Callback failures never store a token or issue a code."""
    authority, _, _, vault = setup()
    reply = authority.callback({"code": "c", "state": "forged"})
    assert reply.status == 400
    google = query(authority.authorize(request()).location)
    denied = authority.callback(
        {"error": "access_denied", "state": google["state"]}
    )
    assert query(denied.location) == {"error": "access_denied", "state": "xyz"}
    refused, _, _, _ = setup(grant=None)
    reply = signin(refused)
    assert query(reply.location)["error"] == "access_denied"
    bare, _, _, store = setup(grant=oauth.Grant(ADA.name))
    assert "code" in query(signin(bare).location)
    assert not store.store.records and not vault.store.records
    unset = oauth.Authority(authority.config, None, None, authority.clock)
    google = query(unset.authorize(request()).location)
    reply = unset.callback({"code": "c", "state": google["state"]})
    assert reply.status == 400 and reply.body["error"] == "server_error"
    assert unset.renew(unset.sign("refresh", 60, {"sub": ADA.name})).name == (
        ADA.name
    )


def response(status: int, body: dict[str, object]) -> Any:
    """Builds an httpx-like response.

    Args:
        status: The HTTP status.
        body: The JSON body.

    Returns:
        The response.
    """
    return types.SimpleNamespace(status_code=status, json=lambda: body)


def test_google() -> None:
    """Google's exchange returns the verified email and refresh."""
    sent: list[tuple[str, dict[str, Any]]] = []
    claims = {
        "iss": "https://accounts.google.com",
        "aud": "client",
        "email": ADA.name,
        "email_verified": True,
    }

    def post(url: str, **options: Any) -> Any:
        """Records a POST and answers it.

        Args:
            url: The endpoint.
            **options: The form and timeout.

        Returns:
            Google's token response.
        """
        sent.append((url, options))
        identity = tokens.sign(claims, b"google-key-unknown-to-us")
        return response(
            200, {"id_token": identity, "refresh_token": "refresh-2"}
        )

    google = oauth.Google("client", "secret", post)
    assert google.exchange("code", URL + "/callback") == oauth.Grant(
        ADA.name, "refresh-2"
    )
    url, options = sent[0]
    assert url == oauth.EXCHANGE
    assert options["data"]["grant_type"] == "authorization_code"
    assert options["data"]["redirect_uri"] == URL + "/callback"
    assert options["data"]["client_secret"] == "secret"
    for change in ({"aud": "other"}, {"email_verified": False}, {"email": ""}):
        claims.update(change)
        with pytest.raises(errors.Denial):
            google.exchange("code", URL + "/callback")
        claims.update(aud="client", email_verified=True, email=ADA.name)
    refused = oauth.Google(
        "client", "secret", lambda url, **_: response(400, {})
    )
    with pytest.raises(errors.Denial, match="refused"):
        refused.exchange("code", URL + "/callback")

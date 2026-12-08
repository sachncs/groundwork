# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the delegated OAuth flow and this server's own tokens."""

import dataclasses
import types
import urllib.parse
from collections.abc import Callable
from typing import Any

import pytest
from google.api_core import exceptions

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
        oauth.Spent(fakes.Ledger()),
    )
    return authority, tick, exchange, vault


def enrolled(*redirects: str) -> str:
    """Registers a client the way the test authorities accept it.

    Args:
        *redirects: The redirect URIs; CLIENT when none are given.

    Returns:
        The client ID.
    """
    registrar = oauth.Authority(
        oauth.Config(url=URL, secret=SECRET, client="google-client"),
        None,
        None,
        Tick().read,
    )
    reply = registrar.register({"redirect_uris": list(redirects or (CLIENT,))})
    return str(reply.body["client_id"])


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
        "client_id": enrolled(),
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
        request(redirect_uri="http://127.0.0.1:1/unbound"),
        request(client_id=""),
        request(client_id="claude"),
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
    google = query(authority.authorize(request()).location)
    finished = {"code": "google-code", "state": google["state"]}
    assert authority.callback(finished).status == 302
    replayed = authority.callback(finished)
    assert replayed.status == 400
    assert replayed.body["error_description"] == "the state was already used"
    reply = authority.token(
        {
            "grant_type": "authorization_code",
            "code": answer["code"],
            "redirect_uri": CLIENT,
            "client_id": enrolled(),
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
    reused = authority.token(
        {
            "grant_type": "refresh_token",
            "refresh_token": str(reply.body["refresh_token"]),
        }
    )
    assert reused.status == 400 and reused.body["error"] == "invalid_grant"
    authority.directory = lambda email: ()
    regrouped = authority.token(
        {
            "grant_type": "refresh_token",
            "refresh_token": str(renewed.body["refresh_token"]),
        }
    )
    left = authority.validate(str(regrouped.body["access_token"]))
    assert left.name == ADA.name and not left.groups
    vault.revoke(ADA)
    revoked = authority.token(
        {
            "grant_type": "refresh_token",
            "refresh_token": str(regrouped.body["refresh_token"]),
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
    assert authority.token({**good, "client_id": enrolled()}).status == 200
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
    with pytest.raises(errors.Denial, match="already used"):
        unset.renew(unset.sign("refresh", 60, {"sub": ADA.name, "jti": "j"}))
    with pytest.raises(errors.Denial, match="already used"):
        authority.renew(authority.sign("refresh", 60, {"sub": ADA.name}))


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


def test_register() -> None:
    """Loopback and allowed redirects register; the ID binds them."""
    authority, _, _, _ = setup()
    assert authority.metadata()["registration_endpoint"] == URL + "/register"
    reply = authority.register(
        {
            "redirect_uris": [CLIENT, "http://localhost:9/cb"],
            "client_name": "x",
        }
    )
    assert reply.status == 201
    assert reply.body["redirect_uris"] == [CLIENT, "http://localhost:9/cb"]
    assert reply.body["token_endpoint_auth_method"] == "none"
    client = str(reply.body["client_id"])
    assert authority.redirects(client) == (CLIENT, "http://localhost:9/cb")
    started = authority.authorize(
        request(client_id=client, redirect_uri="http://localhost:9/cb")
    )
    assert started.location is not None
    assert started.location.startswith(oauth.SIGNIN)
    allowed = dataclasses.replace(
        authority.config, redirects=("https://claude.ai/api/callback",)
    )
    listed = oauth.Authority(allowed, None, None)
    assert (
        listed.register(
            {"redirect_uris": ["https://claude.ai/api/callback"]}
        ).status
        == 201
    )


def test_outside() -> None:
    """Foreign or malformed redirect URIs never register."""
    authority, _, _, _ = setup()
    for uris in (
        ["https://evil.example.com/cb"],
        [CLIENT, "https://localhost/cb"],
    ):
        reply = authority.register({"redirect_uris": uris})
        assert reply.status == 400
        assert reply.body["error"] == "invalid_redirect_uri"
    for listed in (None, [], "http://127.0.0.1/cb", [1], [CLIENT] * 11):
        reply = authority.register({"redirect_uris": listed})
        assert reply.body["error"] == "invalid_client_metadata"


def test_forged() -> None:
    """A tampered or foreign client ID binds no redirect URI."""
    authority, _, _, _ = setup()
    client = enrolled()
    head, body, signature = client.split(".")
    claims = tokens.segment(body)
    claims["redirects"] = [CLIENT, "https://evil.example.com/cb"]
    forged = f"{head}.{tokens.serialize(claims)}.{signature}"
    other = dataclasses.replace(authority.config, secret="t" * 32)
    foreign = oauth.Authority(other, None, None, authority.clock).register(
        {"redirect_uris": [CLIENT]}
    )
    odd = authority.sign("client", 60, {"redirects": "not a list"})
    for bad in (
        forged,
        str(foreign.body["client_id"]),
        odd,
        authority.issue(ADA),
    ):
        assert authority.redirects(bad) == ()
        reply = authority.authorize(request(client_id=bad))
        assert reply.status == 400 and reply.body["error"] == "invalid_request"
    evil = request(
        client_id=forged, redirect_uri="https://evil.example.com/cb"
    )
    assert authority.authorize(evil).status == 400


def test_replay() -> None:
    """A code is redeemed once; a replay is refused."""
    authority, _, _, _ = setup()
    code = query(signin(authority).location)["code"]
    redeem = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": CLIENT,
        "code_verifier": VERIFIER,
    }
    assert authority.token(redeem).status == 200
    replay = authority.token(redeem)
    assert replay.status == 400 and replay.body["error"] == "invalid_grant"
    assert "already used" in str(replay.body["error_description"])
    fresh = query(signin(authority).location)["code"]
    assert fresh != code
    claims = tokens.segment(fresh.split(".")[1])
    del claims["jti"]
    unmarked = authority.sign(
        "code",
        60,
        {
            key: claims[key]
            for key in ("sub", "client", "redirect", "challenge")
        },
    )
    assert authority.token({**redeem, "code": unmarked}).status == 400
    unset = oauth.Authority(authority.config, None, None, authority.clock)
    assert unset.token({**redeem, "code": fresh}).status == 400


def test_collection() -> None:
    """Firestore claims create a document once, with its expiry."""
    created: dict[str, dict[str, Any]] = {}

    def create(key: str, fields: dict[str, Any]) -> None:
        """Creates a document unless it exists.

        Args:
            key: The document name.
            fields: Its fields.

        Raises:
            exceptions.AlreadyExists: The document exists.
        """
        if key in created:
            raise fault(exceptions.AlreadyExists, key)
        created[key] = fields

    reference = types.SimpleNamespace(
        document=lambda key: types.SimpleNamespace(
            create=lambda fields: create(key, fields)
        )
    )
    spent = oauth.Spent(oauth.Collection(reference))
    assert spent.spend("k1", 1_800_000_300.0)
    assert not spent.spend("k1", 1_800_000_300.0)
    assert not spent.spend("", 1_800_000_300.0)
    assert created["k1"]["expiry"].year == 2027


def test_firestore(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real store is built over the named Firestore collection.

    Args:
        monkeypatch: Replaces the Firestore client.
    """
    from google.cloud import firestore  # pylint: disable=import-outside-toplevel

    made: list[str | None] = []

    def client(project: str | None = None) -> Any:
        """Builds a stand-in Firestore client.

        Args:
            project: The project.

        Returns:
            A client whose collection names itself.
        """
        made.append(project)
        return types.SimpleNamespace(collection=lambda name: name)

    monkeypatch.setattr(firestore, "Client", client)
    assert oauth.collection("codes", "acme").reference == "codes"
    assert made == ["acme"]


def fault(kind: Callable[..., Any], message: str) -> Any:
    """Builds a google-api-core error, whose constructor is untyped.

    Args:
        kind: The exception class.
        message: Its message.

    Returns:
        The exception.
    """
    return kind(message)


def test_contention(monkeypatch: pytest.MonkeyPatch) -> None:
    """Aborted creates are retried, then refused, never raised.

    Args:
        monkeypatch: Removes the pause between tries.
    """
    monkeypatch.setattr(oauth, "PAUSE", 0.0)
    outcomes: dict[str, list[Exception | None]] = {
        "once": [fault(exceptions.Aborted, "once"), None],
        "always": [fault(exceptions.Aborted, "always")] * oauth.ATTEMPTS,
    }

    def create(key: str) -> None:
        """Replays the scripted outcome for a document.

        Args:
            key: The document name.

        Raises:
            exceptions.Aborted: The script says the create contended.
        """
        outcome = outcomes[key].pop(0)
        if outcome is not None:
            raise outcome

    reference = types.SimpleNamespace(
        document=lambda key: types.SimpleNamespace(
            create=lambda fields: create(key)
        )
    )
    store = oauth.Collection(reference)
    assert store.claim("once", 1_800_000_300.0)
    assert not store.claim("always", 1_800_000_300.0)
    assert not outcomes["always"]

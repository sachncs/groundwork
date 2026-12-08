# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: each authenticator names callers only from trusted proof."""

import json
import time
import types
from collections.abc import Mapping
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from jwt import algorithms

from groundwork.core import errors
from groundwork.core import values
from groundwork.server import identity
from groundwork.server import oauth
from tests.server import fakes

AUDIENCE = "/projects/123/locations/us-central1/services/groundwork"
ADA = "ada@acme.com"
ROBOT = "harness@acme.iam.gserviceaccount.com"
KID = "iap-1"


class Publisher:
    """IAP's key endpoint, serving one P-256 public key.

    Attributes:
        key: The private key IAP signs with.
        fetched: How many times the keys were fetched.
        status: The HTTP status the endpoint answers with.
    """

    def __init__(self) -> None:
        """Creates a key and publishes its public half."""
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.fetched = 0
        self.status = 200

    def get(self, url: str, **options: Any) -> Any:
        """Serves the JWK set, as httpx.get would.

        Args:
            url: The key URL.
            **options: The timeout.

        Returns:
            A response holding the JWK set.
        """
        del options  # Unused: the answer is fixed.
        assert url == identity.KEYS
        self.fetched += 1
        published = algorithms.ECAlgorithm.to_jwk(
            self.key.public_key(), as_dict=True
        )
        keys = {"keys": [{**published, "kid": KID, "alg": "ES256"}]}
        return types.SimpleNamespace(
            status_code=self.status,
            content=json.dumps(keys).encode("utf-8"),
            headers={},
        )


def assertion(key: ec.EllipticCurvePrivateKey, **changes: object) -> str:
    """Signs an IAP assertion for ada.

    Args:
        key: The key to sign with.
        **changes: Claims to replace or, when None, remove.

    Returns:
        The compact ES256 token.
    """
    now = int(time.time())
    claims: dict[str, object] = {
        "iss": identity.ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + 600,
        "email": ADA,
        "sub": "accounts.google.com:1",
    }
    claims.update(changes)
    kept = {name: value for name, value in claims.items() if value is not None}
    return jwt.encode(kept, key, algorithm="ES256", headers={"kid": KID})


def proxy(publisher: Publisher) -> identity.Proxy:
    """Builds the IAP authenticator over the real key check.

    Args:
        publisher: Serves IAP's keys.

    Returns:
        The authenticator, whose directory puts ada in finance.
    """
    groups = fakes.directory({ADA: ("finance@acme.com",), ROBOT: ()})
    return identity.Proxy(
        AUDIENCE, groups, identity.Keys(publisher.get).verify
    )


def test_proxy() -> None:
    """A valid IAP assertion names its email, with the groups."""
    publisher = Publisher()
    gate = proxy(publisher)
    token = assertion(publisher.key)
    principal = gate.authenticate({identity.HEADER: token})
    assert principal == values.Principal(
        name=ADA, groups=("finance@acme.com",)
    )
    robot = gate.authenticate(
        {identity.HEADER: assertion(publisher.key, email=ROBOT)}
    )
    assert robot.name == ROBOT and not robot.human
    assert publisher.fetched == 1
    with pytest.raises(errors.Invalid, match="audience"):
        identity.Proxy("", fakes.directory({}))
    assert identity.Proxy("a", fakes.directory({})).verify is not None


def test_forged() -> None:
    """Missing, forged or misdirected assertions are refused."""
    publisher = Publisher()
    gate = proxy(publisher)
    stranger = ec.generate_private_key(ec.SECP256R1())
    hour = int(time.time()) - 3600
    cases: tuple[Mapping[str, str], ...] = (
        {},
        {identity.HEADER: "  "},
        {identity.HEADER: "not.a.token"},
        {identity.HEADER: assertion(stranger)},
        {identity.HEADER: assertion(publisher.key, aud="/projects/9/x")},
        {identity.HEADER: assertion(publisher.key, exp=hour)},
        {identity.HEADER: assertion(publisher.key, iss="https://evil")},
        {identity.HEADER: assertion(publisher.key, email=None)},
        {identity.HEADER: assertion(publisher.key, email="o'neil@x")},
        {"authorization": "Bearer " + assertion(publisher.key)},
    )
    for headers in cases:
        with pytest.raises(errors.Denial):
            gate.authenticate(headers)
    unsigned = jwt.encode(
        {"iss": identity.ISSUER, "aud": AUDIENCE, "email": ADA},
        "secret-of-at-least-thirty-two-bytes",
        algorithm="HS256",
        headers={"kid": KID},
    )
    with pytest.raises(errors.Denial):
        gate.authenticate({identity.HEADER: unsigned})


def constant(claims: Mapping[str, object]) -> identity.Verify:
    """Builds a verifier that vouches for any assertion.

    Args:
        claims: The claims it returns.

    Returns:
        The verifier.
    """

    def verify(token: str, audience: str) -> Mapping[str, object]:
        """Vouches for the assertion.

        Args:
            token: The assertion; unused.
            audience: The audience; unused.

        Returns:
            The fixed claims.
        """
        del token, audience  # Unused: every assertion passes.
        return claims

    return verify


def test_lax() -> None:
    """Claims are checked again whatever the injected verifier says."""
    claims: dict[str, object] = {
        "iss": identity.ISSUER,
        "aud": AUDIENCE,
        "exp": 1,
        "email": ADA,
    }
    for name, value in (("iss", "x"), ("aud", "x"), ("exp", None)):
        lax = constant({**claims, name: value})
        gate = identity.Proxy(AUDIENCE, fakes.directory({}), lax)
        with pytest.raises(errors.Denial, match="invalid IAP"):
            gate.authenticate({identity.HEADER: "x"})


def test_keys() -> None:
    """Keys are reused for their life, and only good answers kept."""
    publisher = Publisher()
    moment = [0.0]
    keys = identity.Keys(publisher.get, lambda: moment[0], life=60.0)
    token = assertion(publisher.key)
    assert keys.verify(token, AUDIENCE)["email"] == ADA
    assert keys.verify(token, AUDIENCE)["email"] == ADA
    assert publisher.fetched == 1
    moment[0] = 61.0
    keys.verify(token, AUDIENCE)
    assert publisher.fetched == 2
    moment[0] = 200.0
    publisher.status = 503
    with pytest.raises(errors.Denial, match="invalid IAP"):
        keys.verify(token, AUDIENCE)
    with pytest.raises(errors.Denial, match="invalid IAP"):
        keys.verify(token, AUDIENCE)
    assert publisher.fetched == 4
    with pytest.raises(errors.Denial, match="only keys"):
        keys.fetch(identity.KEYS, method="POST")


def test_bearer() -> None:
    """User tokens name their subject; anything else is refused."""
    authority = oauth.Authority(
        oauth.Config(
            url="https://mcp.example.com", secret="s" * 32, client=""
        ),
        None,
        None,
    )
    gate = identity.Bearer(authority)
    ada = values.Principal(name=ADA, groups=("finance",))
    token = authority.issue(ada)
    assert gate.authenticate({"authorization": f"Bearer {token}"}) == ada
    for header in ("", "Basic x", "Bearer ", "Bearer forged"):
        with pytest.raises(errors.Denial):
            gate.authenticate({"authorization": header})


def test_development() -> None:
    """The development principal is named only when enabled."""
    ada = values.Principal(name=ADA)
    with pytest.raises(errors.Denial, match="not enabled"):
        identity.Development(ada).authenticate({})
    enabled = identity.Development(ada, enabled=True)
    assert enabled.authenticate({"authorization": "anything"}) == ada


def test_seam() -> None:
    """Every authenticator refuses a request that proves nothing."""
    publisher = Publisher()
    authority = oauth.Authority(
        oauth.Config(
            url="https://mcp.example.com", secret="s" * 32, client=""
        ),
        None,
        None,
    )
    subjects: tuple[identity.Authenticator, ...] = (
        identity.Bearer(authority),
        proxy(publisher),
        identity.Development(values.Principal(name=ADA)),
    )
    for subject in subjects:
        with pytest.raises(errors.Denial):
            subject.authenticate({})

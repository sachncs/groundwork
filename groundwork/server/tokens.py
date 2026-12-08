# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tokens: compact JSON Web Tokens signed with HMAC SHA-256.

The server signs its own tokens with one secret and accepts only
tokens it signed. A token is three base64url parts joined by dots:
a header naming the HS256 algorithm, the claims, and the signature
over the first two parts. Any other algorithm, a token from Google,
or a single altered byte fails verification.

Typical use:

    >>> from groundwork.server import tokens
    >>> secret = b"k" * 32
    >>> token = tokens.sign({"sub": "ada@example.com"}, secret)
    >>> tokens.verify(token, secret)
    {'sub': 'ada@example.com'}
    >>> tokens.encode(b"hi")
    'aGk'
"""

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Mapping

from groundwork.core import errors

HEADER = {"alg": "HS256", "typ": "JWT"}
ALGORITHM = "HS256"


def encode(raw: bytes) -> str:
    """Writes bytes as base64url text without padding.

    Args:
        raw: The bytes.

    Returns:
        The text.
    """
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode(text: str) -> bytes:
    """Reads base64url text written with or without padding.

    Args:
        text: The text.

    Returns:
        The bytes.

    Raises:
        binascii.Error: The text is not base64url.
        UnicodeEncodeError: The text is not ASCII.
    """
    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def serialize(value: Mapping[str, object]) -> str:
    """Writes a mapping as compact, key-sorted JSON in base64url.

    Args:
        value: The mapping.

    Returns:
        The encoded segment.
    """
    text = json.dumps(dict(value), separators=(",", ":"), sort_keys=True)
    return encode(text.encode("utf-8"))


def mac(message: str, secret: bytes) -> bytes:
    """Computes the HMAC SHA-256 of a message.

    Args:
        message: The signed text: header and claims segments.
        secret: The signing key.

    Returns:
        The signature bytes.
    """
    return hmac.new(secret, message.encode("utf-8"), hashlib.sha256).digest()


def sign(claims: Mapping[str, object], secret: bytes) -> str:
    """Signs claims as an HS256 token.

    Args:
        claims: The claims; values must be JSON-serializable.
        secret: The signing key.

    Returns:
        The compact token.
    """
    message = f"{serialize(HEADER)}.{serialize(claims)}"
    return f"{message}.{encode(mac(message, secret))}"


def payload(token: str) -> dict[str, object]:
    """Reads a token's claims without checking its signature.

    Use this only for a token received straight from its issuer over
    TLS, such as a Google ID token from Google's token endpoint.

    Args:
        token: A compact JWT.

    Returns:
        The claims.

    Raises:
        groundwork.core.errors.Denial: The token is not a JWT whose
            claims are a JSON object.
    """
    parts = token.split(".")
    if len(parts) != 3:
        raise errors.Denial("invalid token")
    return segment(parts[1])


def segment(text: str) -> dict[str, object]:
    """Reads one base64url segment holding a JSON object.

    Args:
        text: The segment.

    Returns:
        The object.

    Raises:
        groundwork.core.errors.Denial: The segment is not base64url
            JSON holding an object.
    """
    try:
        found = json.loads(decode(text))
    except (binascii.Error, UnicodeError, ValueError) as error:
        raise errors.Denial("invalid token") from error
    if not isinstance(found, dict):
        raise errors.Denial("invalid token")
    return found


def verify(token: str, secret: bytes) -> dict[str, object]:
    """Checks a token's algorithm and signature and reads its claims.

    The signature is compared in constant time. Expiry, issuer and
    audience are the caller's to check.

    Args:
        token: A compact JWT.
        secret: The signing key.

    Returns:
        The claims.

    Raises:
        groundwork.core.errors.Denial: The token is malformed, names
            another algorithm, or was not signed with the secret.
    """
    parts = token.split(".")
    if len(parts) != 3:
        raise errors.Denial("invalid token")
    head, body, signature = parts
    if segment(head).get("alg") != ALGORITHM:
        raise errors.Denial("invalid token")
    try:
        given = decode(signature)
    except (binascii.Error, UnicodeError) as error:
        raise errors.Denial("invalid token") from error
    if not hmac.compare_digest(given, mac(f"{head}.{body}", secret)):
        raise errors.Denial("invalid token")
    return segment(body)

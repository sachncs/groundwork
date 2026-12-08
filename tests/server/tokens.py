# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: HS256 tokens verify only when signed by the same secret."""

import pytest

from groundwork.core import errors
from groundwork.server import tokens

SECRET = b"s" * 32


def test_roundtrip() -> None:
    """A signed token verifies and gives back its claims."""
    token = tokens.sign({"sub": "ada", "exp": 5}, SECRET)
    assert token.count(".") == 2
    assert tokens.verify(token, SECRET) == {"sub": "ada", "exp": 5}
    assert tokens.payload(token) == {"sub": "ada", "exp": 5}
    assert tokens.decode(tokens.encode(b"\xff\x00")) == b"\xff\x00"


def test_refused() -> None:
    """Other secrets, algorithms, shapes and alterations are refused."""
    token = tokens.sign({"sub": "ada"}, SECRET)
    head, body, signature = token.split(".")
    forged = tokens.serialize({"sub": "eve"})
    unsigned = tokens.serialize({"alg": "none", "typ": "JWT"})
    rsa = tokens.serialize({"alg": "RS256", "typ": "JWT"})
    listed = tokens.encode(b"[1]")
    accented = tokens.encode("é".encode())
    cases = (
        token[:-2] + ("AA" if token[-2:] != "AA" else "BB"),
        f"{head}.{forged}.{signature}",
        f"{unsigned}.{body}.",
        f"{rsa}.{body}.{signature}",
        f"{head}.{body}.!!",
        f"{head}.{body}.é",
        f"{head}.{body}",
        "ya29.opaque-google-access-token",
        "a.b.c",
        f"{listed}.{body}.{signature}",
        f"{head}.{accented}.{signature}",
    )
    for case in cases:
        with pytest.raises(errors.Denial, match="invalid token"):
            tokens.verify(case, SECRET)
    with pytest.raises(errors.Denial):
        tokens.verify(token, b"t" * 32)
    with pytest.raises(errors.Denial):
        tokens.payload("only.two")

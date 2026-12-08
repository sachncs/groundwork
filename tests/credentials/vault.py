# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the vault keeps refresh tokens sealed per principal."""

import types
from typing import Any

import pytest
from google.cloud import firestore
from google.cloud import kms

from groundwork.core import errors
from groundwork.core import values
from groundwork.credentials import vault
from tests.credentials import fakes

ADA = values.Principal(name="ada@example.com")
BOB = values.Principal(name="bob@example.com")


def test_roundtrip() -> None:
    """A kept token is fetched back unchanged, and stored sealed."""
    memory = fakes.Memory()
    safe = vault.Vault(memory, fakes.Seal())
    safe.keep(ADA, "secret-refresh")
    assert b"secret-refresh" not in memory.records[ADA.name]
    assert safe.fetch(ADA) == "secret-refresh"


def test_absent() -> None:
    """Fetching a token never kept is a denial."""
    safe = vault.Vault(fakes.Memory(), fakes.Seal())
    with pytest.raises(errors.Denial):
        safe.fetch(ADA)


def test_revoke() -> None:
    """A revoked token cannot be fetched; revoking twice is fine."""
    safe = vault.Vault(fakes.Memory(), fakes.Seal())
    safe.keep(ADA, "refresh")
    safe.revoke(ADA)
    safe.revoke(ADA)
    with pytest.raises(errors.Denial):
        safe.fetch(ADA)


def test_bound() -> None:
    """A token moved to another principal's record cannot be opened."""
    memory = fakes.Memory()
    safe = vault.Vault(memory, fakes.Seal())
    safe.keep(ADA, "ada-refresh")
    memory.records[BOB.name] = memory.records[ADA.name]
    with pytest.raises(ValueError):
        safe.fetch(BOB)


class Snapshot:
    """A fake Firestore document snapshot.

    Attributes:
        exists: True when the document exists.
        fields: The document's fields.
    """

    def __init__(self, fields: dict[str, Any] | None) -> None:
        """Creates the snapshot.

        Args:
            fields: The fields, or None for a missing document.
        """
        self.exists = fields is not None
        self.fields = fields or {}

    def get(self, field: str) -> Any:
        """Reads one field.

        Args:
            field: The field's name.

        Returns:
            The field's value.
        """
        return self.fields[field]


class Reference:
    """A fake Firestore collection and document reference in one.

    Attributes:
        documents: The documents' fields, by name.
        current: The name last passed to document().
    """

    def __init__(self) -> None:
        """Creates an empty collection."""
        self.documents: dict[str, dict[str, Any]] = {}
        self.current = ""

    def document(self, name: str) -> "Reference":
        """Selects a document.

        Args:
            name: The document's name.

        Returns:
            This reference, now pointing at the document.
        """
        self.current = name
        return self

    def get(self) -> Snapshot:
        """Reads the selected document.

        Returns:
            Its snapshot.
        """
        return Snapshot(self.documents.get(self.current))

    def set(self, fields: dict[str, Any]) -> None:
        """Replaces the selected document.

        Args:
            fields: The new fields.
        """
        self.documents[self.current] = fields

    def delete(self) -> None:
        """Deletes the selected document, if present."""
        self.documents.pop(self.current, None)


class Client:
    """A fake KMS client that records each request.

    Attributes:
        requests: Every request, in order.
        seal: The cipher it delegates to.
    """

    def __init__(self) -> None:
        """Creates the client."""
        self.requests: list[dict[str, Any]] = []
        self.seal = fakes.Seal()

    def encrypt(self, request: dict[str, Any]) -> types.SimpleNamespace:
        """Encrypts as KMS would.

        Args:
            request: The KMS request.

        Returns:
            A response with the ciphertext.
        """
        self.requests.append(request)
        blob = self.seal.encrypt(
            request["plaintext"], request["additional_authenticated_data"]
        )
        return types.SimpleNamespace(ciphertext=blob)

    def decrypt(self, request: dict[str, Any]) -> types.SimpleNamespace:
        """Decrypts as KMS would.

        Args:
            request: The KMS request.

        Returns:
            A response with the plaintext.
        """
        self.requests.append(request)
        plain = self.seal.decrypt(
            request["ciphertext"], request["additional_authenticated_data"]
        )
        return types.SimpleNamespace(plaintext=plain)


def test_cloud() -> None:
    """The Firestore store and KMS cipher keep and open a token."""
    reference = Reference()
    client = Client()
    name = "projects/p/locations/l/keyRings/r/cryptoKeys/k"
    safe = vault.Vault(vault.Collection(reference), vault.Key(client, name))
    safe.keep(ADA, "refresh")
    assert set(reference.documents) == {ADA.name}
    assert safe.fetch(ADA) == "refresh"
    for request in client.requests:
        assert request["name"] == name
        assert request["additional_authenticated_data"] == b"ada@example.com"
    with pytest.raises(errors.Denial):
        safe.fetch(BOB)
    safe.revoke(ADA)
    assert not reference.documents


def test_factories(monkeypatch: pytest.MonkeyPatch) -> None:
    """The factories build the real clients only when called.

    Args:
        monkeypatch: Replaces the Google client constructors.
    """
    reference = Reference()

    class Store:
        """A fake Firestore client.

        Attributes:
            project: The project it was built for.
        """

        def __init__(self, project: str | None = None) -> None:
            """Records the project.

            Args:
                project: The Google Cloud project.
            """
            self.project = project

        def collection(self, name: str) -> Reference:
            """Opens a collection.

            Args:
                name: The collection's name.

            Returns:
                The fake reference.
            """
            assert name == "tokens"
            return reference

    monkeypatch.setattr(firestore, "Client", Store)
    monkeypatch.setattr(kms, "KeyManagementServiceClient", Client)
    store = vault.collection("tokens", "example")
    assert store.reference is reference
    cipher = vault.key("keyname")
    assert isinstance(cipher.client, Client)
    assert cipher.name == "keyname"

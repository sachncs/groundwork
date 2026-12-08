# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Fakes for the credentials tests: a store, a cipher and a token.

They stand in for Firestore, Cloud KMS and google-auth credentials so
every mode can be tested without a network.

Typical use:

    >>> memory = Memory()
    >>> memory.put("ada", b"x")
    >>> memory.get("ada")
    b'x'
"""

from typing import Any


class Memory:
    """A store held in a dictionary.

    Attributes:
        records: The sealed tokens, by principal name.
    """

    def __init__(self) -> None:
        """Creates an empty store."""
        self.records: dict[str, bytes] = {}

    def get(self, name: str) -> bytes | None:
        """Reads a record.

        Args:
            name: The principal's name.

        Returns:
            The record, or None.
        """
        return self.records.get(name)

    def put(self, name: str, blob: bytes) -> None:
        """Writes a record.

        Args:
            name: The principal's name.
            blob: The sealed token.
        """
        self.records[name] = blob

    def delete(self, name: str) -> None:
        """Deletes a record, if present.

        Args:
            name: The principal's name.
        """
        self.records.pop(name, None)


class Seal:
    """A cipher that XORs bytes and tags them with their context.

    Attributes:
        mask: The byte every plain byte is XORed with.
    """

    def __init__(self, mask: int = 0x5A) -> None:
        """Creates the cipher.

        Args:
            mask: The byte every plain byte is XORed with.
        """
        self.mask = mask

    def encrypt(self, plain: bytes, context: bytes) -> bytes:
        """Seals bytes.

        Args:
            plain: The bytes to seal.
            context: The context to bind them to.

        Returns:
            The context, a separator and the masked bytes.
        """
        return context + b"|" + bytes(b ^ self.mask for b in plain)

    def decrypt(self, blob: bytes, context: bytes) -> bytes:
        """Opens bytes sealed with the same context.

        Args:
            blob: The sealed bytes.
            context: The context they were sealed with.

        Returns:
            The plain bytes.

        Raises:
            ValueError: The context does not match.
        """
        bound, _, masked = blob.partition(b"|")
        if bound != context:
            raise ValueError("context mismatch")
        return bytes(b ^ self.mask for b in masked)


class Token:
    """Credentials that only record how they were built.

    Attributes:
        scopes: The scopes they were built with.
        kwargs: Every keyword argument they were built with.
    """

    def __init__(self, **kwargs: Any) -> None:
        """Records the keyword arguments.

        Args:
            **kwargs: The arguments a google-auth constructor takes.
        """
        self.kwargs = kwargs
        self.scopes = kwargs.get("scopes") or kwargs.get("target_scopes")

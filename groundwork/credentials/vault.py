# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The vault: each user's Google refresh token, kept encrypted.

User mode needs the caller's own Google grant on every call. The vault
keeps one refresh token per principal in a store, sealed by a cipher
before it is written and opened only when it is read back. Each
ciphertext is bound to its principal's name, so a token moved to
another principal's record cannot be opened.

In production the store is a Firestore collection and the cipher a
Cloud KMS key; collection() and key() build them. The Google client
libraries are imported only when those factories run.

Typical use:

    >>> from groundwork.core import values
    >>> class Memory:
    ...     def __init__(self):
    ...         self.records = {}
    ...     def get(self, name):
    ...         return self.records.get(name)
    ...     def put(self, name, blob):
    ...         self.records[name] = blob
    ...     def delete(self, name):
    ...         self.records.pop(name, None)
    >>> class Mirror:
    ...     def encrypt(self, plain, context):
    ...         return plain[::-1]
    ...     def decrypt(self, blob, context):
    ...         return blob[::-1]
    >>> vault = Vault(Memory(), Mirror())
    >>> ada = values.Principal(name="ada@example.com")
    >>> vault.keep(ada, "refresh")
    >>> vault.fetch(ada)
    'refresh'
"""

from typing import Any, Protocol

from groundwork.core import errors
from groundwork.core import values

FIELD = "token"

# Protocol stubs state the contract in their docstrings, so the Returns
# sections describe behaviour the stub body cannot show.
# pylint: disable=redundant-returns-doc


class Store(Protocol):
    """Where sealed tokens are kept, one record per principal name.

    Contract:
        get returns exactly the bytes last put under a name, or None
        when nothing is kept. delete of an absent name is a no-op.
    """

    def get(self, name: str) -> bytes | None:
        """Reads the sealed token kept under a name.

        Args:
            name: The principal's name.

        Returns:
            The sealed token, or None when none is kept.
        """
        ...

    def put(self, name: str, blob: bytes) -> None:
        """Keeps a sealed token under a name, replacing any other.

        Args:
            name: The principal's name.
            blob: The sealed token.
        """
        ...

    def delete(self, name: str) -> None:
        """Forgets the sealed token kept under a name.

        Args:
            name: The principal's name.
        """
        ...


class Cipher(Protocol):
    """Seals and opens tokens, bound to a context.

    Contract:
        decrypt(encrypt(plain, context), context) == plain, and
        decrypt fails when given a different context.
    """

    def encrypt(self, plain: bytes, context: bytes) -> bytes:
        """Seals bytes.

        Args:
            plain: The bytes to seal.
            context: Authenticated bytes the ciphertext is bound to.

        Returns:
            The ciphertext.
        """
        ...

    def decrypt(self, blob: bytes, context: bytes) -> bytes:
        """Opens bytes sealed by encrypt.

        Args:
            blob: The ciphertext.
            context: The context it was sealed with.

        Returns:
            The original bytes.
        """
        ...


class Vault:
    """Keeps, fetches and revokes users' refresh tokens.

    Attributes:
        store: Where sealed tokens are kept.
        cipher: Seals and opens tokens.
    """

    def __init__(self, store: Store, cipher: Cipher) -> None:
        """Creates the vault.

        Args:
            store: Where sealed tokens are kept.
            cipher: Seals and opens tokens.
        """
        self.store = store
        self.cipher = cipher

    def keep(self, principal: values.Principal, token: str) -> None:
        """Seals and keeps a principal's refresh token.

        Replaces any token already kept for the principal.

        Args:
            principal: The user who granted access.
            token: The Google refresh token.
        """
        context = principal.name.encode()
        blob = self.cipher.encrypt(token.encode(), context)
        self.store.put(principal.name, blob)

    def fetch(self, principal: values.Principal) -> str:
        """Reads and opens a principal's refresh token.

        Args:
            principal: The caller.

        Returns:
            The Google refresh token.

        Raises:
            groundwork.core.errors.Denial: No token is kept for the
                principal, so they have not granted access.
        """
        blob = self.store.get(principal.name)
        if blob is None:
            raise errors.Denial(f"{principal.name} has not granted access")
        return self.cipher.decrypt(blob, principal.name.encode()).decode()

    def revoke(self, principal: values.Principal) -> None:
        """Forgets a principal's refresh token, if any is kept.

        Args:
            principal: The user whose grant is withdrawn.
        """
        self.store.delete(principal.name)


class Collection:
    """A store over one Firestore collection.

    Each principal's sealed token is a document named by the
    principal, holding the token in one bytes field.

    Attributes:
        reference: The Firestore collection reference.
    """

    def __init__(self, reference: Any) -> None:
        """Creates the store.

        Args:
            reference: A google.cloud.firestore CollectionReference.
        """
        self.reference = reference

    def get(self, name: str) -> bytes | None:
        """Reads the sealed token kept under a name.

        Args:
            name: The principal's name, the document's name.

        Returns:
            The sealed token, or None when no document exists.
        """
        snapshot = self.reference.document(name).get()
        if not snapshot.exists:
            return None
        return bytes(snapshot.get(FIELD))

    def put(self, name: str, blob: bytes) -> None:
        """Writes the sealed token, replacing the document.

        Args:
            name: The principal's name, the document's name.
            blob: The sealed token.
        """
        self.reference.document(name).set({FIELD: blob})

    def delete(self, name: str) -> None:
        """Deletes the document, if it exists.

        Args:
            name: The principal's name, the document's name.
        """
        self.reference.document(name).delete()


class Key:
    """A cipher over one Cloud KMS symmetric key.

    The context is passed as additional authenticated data, so KMS
    refuses to open a ciphertext under any other context.

    Attributes:
        client: The KMS KeyManagementServiceClient.
        name: The key's resource name.
    """

    def __init__(self, client: Any, name: str) -> None:
        """Creates the cipher.

        Args:
            client: A KMS KeyManagementServiceClient.
            name: The key's resource name, such as
                "projects/p/locations/l/keyRings/r/cryptoKeys/k".
        """
        self.client = client
        self.name = name

    def encrypt(self, plain: bytes, context: bytes) -> bytes:
        """Seals bytes with the key.

        Args:
            plain: The bytes to seal.
            context: Authenticated bytes the ciphertext is bound to.

        Returns:
            The ciphertext.
        """
        response = self.client.encrypt(
            request={
                "name": self.name,
                "plaintext": plain,
                "additional_authenticated_data": context,
            }
        )
        return bytes(response.ciphertext)

    def decrypt(self, blob: bytes, context: bytes) -> bytes:
        """Opens bytes sealed with the key.

        Args:
            blob: The ciphertext.
            context: The context it was sealed with.

        Returns:
            The original bytes.
        """
        response = self.client.decrypt(
            request={
                "name": self.name,
                "ciphertext": blob,
                "additional_authenticated_data": context,
            }
        )
        return bytes(response.plaintext)


def collection(name: str, project: str | None = None) -> Collection:
    """Builds the store over a real Firestore collection.

    Imports the Firestore client library on first use.

    Args:
        name: The collection's name.
        project: The Google Cloud project, or None for the default.

    Returns:
        The store.
    """
    # pylint: disable-next=import-outside-toplevel
    from google.cloud import firestore

    return Collection(firestore.Client(project=project).collection(name))


def key(name: str) -> Key:
    """Builds the cipher over a real Cloud KMS key.

    Imports the KMS client library on first use.

    Args:
        name: The key's resource name.

    Returns:
        The cipher.
    """
    # pylint: disable-next=import-outside-toplevel
    from google.cloud import kms

    return Key(kms.KeyManagementServiceClient(), name)

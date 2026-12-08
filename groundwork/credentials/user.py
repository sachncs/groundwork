# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""User mode: calls run as the caller, with their own Google grant.

The server is an OAuth client of Google. When a user consents, the
server keeps their refresh token in the vault. On each call, this mode
fetches that token and builds fresh credentials from it, through the
server's own OAuth client and the read-only scopes. Every call builds
a new object, so no two principals ever share credentials.

Typical use:

    >>> from groundwork.core import values
    >>> class Fixed:
    ...     def fetch(self, principal):
    ...         return "refresh"
    >>> def build(**kwargs):
    ...     return kwargs["refresh_token"]
    >>> mode = User(Fixed(), "client", "secret", build)
    >>> mode.issue(values.Principal(name="ada@example.com"))
    'refresh'
"""

from collections.abc import Callable

from google.oauth2 import credentials

from groundwork.core import values
from groundwork.credentials import scopes
from groundwork.credentials import vault as vaults

TOKEN = "https://oauth2.googleapis.com/token"


class User:
    """Issues credentials built from the caller's own refresh token.

    Attributes:
        name: The mode's name, "user".
        vault: Where refresh tokens are kept.
        client: The server's OAuth client ID.
        secret: The server's OAuth client secret.
        build: Builds credentials from keyword arguments named as
            google.oauth2.credentials.Credentials names them.
    """

    name = "user"

    def __init__(
        self,
        vault: vaults.Vault,
        client: str,
        secret: str,
        build: Callable[..., object] = credentials.Credentials,
    ) -> None:
        """Creates the mode.

        Args:
            vault: Where refresh tokens are kept.
            client: The server's OAuth client ID.
            secret: The server's OAuth client secret.
            build: Builds credentials; defaults to
                google.oauth2.credentials.Credentials.
        """
        self.vault = vault
        self.client = client
        self.secret = secret
        self.build = build

    def issue(self, principal: values.Principal) -> object:
        """Issues new read-only credentials acting as the caller.

        Args:
            principal: The caller.

        Returns:
            New credentials that refresh from the caller's own token.

        Raises:
            groundwork.core.errors.Denial: The caller has not granted
                access, so the vault holds no token for them.
        """
        token = self.vault.fetch(principal)
        return self.build(
            token=None,
            refresh_token=token,
            client_id=self.client,
            client_secret=self.secret,
            token_uri=TOKEN,
            scopes=list(scopes.READONLY),
        )

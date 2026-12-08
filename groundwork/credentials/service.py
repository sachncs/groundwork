# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Service mode: every call runs as one account, for development.

The server's own application default credentials, narrowed to the
read-only scopes, serve every principal alike. Deploy refuses this
mode; it exists for local development and evaluation only.

Typical use:

    >>> from groundwork.core import values
    >>> def default(scopes):
    ...     return ("credentials", "project")
    >>> Service(default).issue(values.Principal(name="ada@example.com"))
    'credentials'
"""

from collections.abc import Callable
from typing import Any

import google.auth

from groundwork.core import values
from groundwork.credentials import scopes


class Service:
    """Issues the application default credentials to every caller.

    Attributes:
        name: The mode's name, "service".
        default: Finds application default credentials. It takes the
            scopes as a keyword and returns a pair of credentials and
            project, as google.auth.default does.
    """

    name = "service"

    def __init__(
        self, default: Callable[..., tuple[Any, Any]] = google.auth.default
    ) -> None:
        """Creates the mode.

        Args:
            default: Finds application default credentials; defaults
                to google.auth.default.
        """
        self.default = default

    def issue(self, principal: values.Principal) -> object:
        """Issues the shared read-only credentials.

        Args:
            principal: The caller. Ignored: every caller is served by
                the same account.

        Returns:
            Application default credentials with read-only scopes.
        """
        del principal
        credentials, _ = self.default(scopes=list(scopes.READONLY))
        return credentials

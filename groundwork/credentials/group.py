# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Group mode: calls run as an impersonated account per group.

The server maps each group to a service account that holds that
group's read roles. A caller gets short-lived credentials for the
account of the first of their groups that has one, impersonated from
the server's own identity and narrowed to the read-only scopes.

Typical use:

    >>> from groundwork.core import values
    >>> def impersonate(**kwargs):
    ...     return kwargs["target_principal"]
    >>> mode = Group({"analysts": "reader@example.com"}, impersonate)
    >>> mode.issue(values.Principal(name="ada", groups=("analysts",)))
    'reader@example.com'
"""

from collections.abc import Callable, Mapping
from typing import Any

import google.auth
from google.auth import impersonated_credentials

from groundwork.core import errors
from groundwork.core import values
from groundwork.credentials import scopes

LIFETIME = 300


def assume(**kwargs: Any) -> object:
    """Assumes an account by impersonating it as the server.

    Args:
        **kwargs: Keyword arguments for
            google.auth.impersonated_credentials.Credentials, except
            the source credentials, which this function supplies.

    Returns:
        Impersonated credentials. No network call is made until they
        are first refreshed.
    """
    server, _ = google.auth.default()
    build: Callable[..., object] = impersonated_credentials.Credentials
    return build(source_credentials=server, **kwargs)


class Group:
    """Issues credentials for the account mapped to a caller's group.

    Attributes:
        name: The mode's name, "group".
        accounts: The service account email for each group.
        impersonate: Builds impersonated credentials from keyword
            arguments named as google-auth names them.
    """

    name = "group"

    def __init__(
        self,
        accounts: Mapping[str, str],
        impersonate: Callable[..., object] = assume,
    ) -> None:
        """Creates the mode.

        Args:
            accounts: The service account email for each group.
            impersonate: Builds impersonated credentials; defaults to
                assume, which impersonates as the server.
        """
        self.accounts = dict(accounts)
        self.impersonate = impersonate

    def issue(self, principal: values.Principal) -> object:
        """Issues short-lived read-only credentials for the caller.

        Args:
            principal: The caller, with their groups in order.

        Returns:
            Credentials impersonating the account of the first of the
            caller's groups that has one.

        Raises:
            groundwork.core.errors.Denial: None of the caller's groups
                has an account.
        """
        for group in principal.groups:
            account = self.accounts.get(group)
            if account is not None:
                return self.impersonate(
                    target_principal=account,
                    target_scopes=list(scopes.READONLY),
                    lifetime=LIFETIME,
                )
        raise errors.Denial(f"no group of {principal.name} has an account")

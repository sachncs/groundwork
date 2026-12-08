# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Directory: the groups a caller belongs to.

In group mode a caller's groups decide which service account their
data calls run as and which group-restricted concepts they see.
Directory asks the Cloud Identity Groups API for every group a person
belongs to, directly or through other groups, as the server itself.
The groups are named by their email, as access.groups names them.
Each answer is reused for a while, so a busy caller costs one lookup
per lifetime; a failed lookup is never reused.

Typical use, with a stand-in for httpx.get and the credentials:

    >>> import types
    >>> from groundwork.server import directory
    >>> found = {"memberships": [{"groupKey": {"id": "fin@acme.com"}}]}
    >>> def get(url, **options):
    ...     return types.SimpleNamespace(status_code=200,
    ...                                  json=lambda: found)
    >>> badge = types.SimpleNamespace(valid=True, token="t")
    >>> directory.Directory(get, badge).groups("ada@acme.com")
    ('fin@acme.com',)
"""

import re
import time
from collections.abc import Callable
from typing import Any

import httpx
from google.auth import exceptions

from groundwork.core import errors

SEARCH = (
    "https://cloudidentity.googleapis.com/v1/groups/-/memberships"
    ":searchTransitiveGroups"
)
SCOPE = "https://www.googleapis.com/auth/cloud-identity.groups.readonly"
LABEL = "cloudidentity.googleapis.com/groups.discussion_forum"
EMAIL = re.compile(r"^[^\s'\"\\@]+@[^\s'\"\\@]+$")
CACHE = 300.0
CAPACITY = 10000
PAGES = 20


def query(email: str) -> str:
    """Writes the Cloud Identity query for a member's groups.

    Args:
        email: The member's email, already checked to hold no quote.

    Returns:
        The query: the member, and only email groups.
    """
    return f"member_key_id == '{email}' && '{LABEL}' in labels"


def emails(page: dict[str, Any]) -> tuple[str, ...]:
    """Reads the group emails of one page of the API's answer.

    Args:
        page: The parsed JSON of one response.

    Returns:
        The groupKey.id of each membership, in order.
    """
    listed = page.get("memberships")
    found: list[str] = []
    for membership in listed if isinstance(listed, list) else ():
        key = (
            membership.get("groupKey")
            if isinstance(membership, dict)
            else None
        )
        name = key.get("id") if isinstance(key, dict) else None
        if isinstance(name, str) and name:
            found.append(name)
    return tuple(found)


class Directory:
    """Finds the groups a person belongs to, through Cloud Identity.

    Attributes:
        get: Sends a GET request, as httpx.get does.
        credentials: The server's own Google credentials, or None to
            read application default credentials on first use.
        clock: Reads a monotonic time in seconds.
        life: Seconds an answer is reused.
        cache: Each email's groups, with when they were read.
    """

    def __init__(
        self,
        get: Callable[..., Any] = httpx.get,
        credentials: Any = None,
        clock: Callable[[], float] = time.monotonic,
        life: float = CACHE,
    ) -> None:
        """Creates the directory.

        Args:
            get: Sends a GET request; defaults to httpx.get.
            credentials: The server's Google credentials; None reads
                application default credentials on first use.
            clock: Reads a monotonic time in seconds.
            life: Seconds an answer is reused; zero never reuses.
        """
        self.get = get
        self.credentials = credentials
        self.clock = clock
        self.life = life
        self.cache: dict[str, tuple[float, tuple[str, ...]]] = {}

    def authorization(self) -> str:
        """Writes the server's own bearer authorization.

        Imports google-auth's default credentials and its transport
        only when they are first needed. Side effect: the credentials
        are read or refreshed when they are missing or expired.

        Returns:
            The Authorization header value.
        """
        if self.credentials is None:
            # pylint: disable-next=import-outside-toplevel
            import google.auth

            self.credentials, _ = google.auth.default(scopes=[SCOPE])
        if not getattr(self.credentials, "valid", False):
            # pylint: disable-next=import-outside-toplevel
            from google.auth.transport import requests

            self.credentials.refresh(requests.Request())
        return f"Bearer {self.credentials.token}"

    def groups(self, email: str) -> tuple[str, ...]:
        """Lists the groups a person belongs to, directly or not.

        Side effect: the answer is kept for life seconds.

        Args:
            email: The person's verified email.

        Returns:
            The groups' emails, in the order Cloud Identity lists
            them.

        Raises:
            groundwork.core.errors.Denial: The email is malformed, or
                Cloud Identity did not answer.
        """
        if not EMAIL.match(email):
            raise errors.Denial("the caller's email is malformed")
        now = self.clock()
        kept = self.cache.get(email)
        if kept is not None and now - kept[0] < self.life:
            return kept[1]
        found = self.search(email)
        if len(self.cache) >= CAPACITY:
            self.cache.clear()
        self.cache[email] = (now, found)
        return found

    def search(self, email: str) -> tuple[str, ...]:
        """Asks Cloud Identity for every group of a member.

        Args:
            email: The member's checked email.

        Returns:
            The groups' emails, across at most PAGES pages.

        Raises:
            groundwork.core.errors.Denial: The server's credentials
                could not be read, or a request failed or was refused.
        """
        found: list[str] = []
        token = ""
        for _ in range(PAGES):
            fields = {"query": query(email)}
            if token:
                fields["pageToken"] = token
            try:
                response = self.get(
                    SEARCH,
                    params=fields,
                    headers={"Authorization": self.authorization()},
                    timeout=10.0,
                )
                page = response.json() if response.status_code == 200 else None
            except (
                httpx.HTTPError,
                exceptions.GoogleAuthError,
                ValueError,
            ) as error:
                raise errors.Denial("the directory did not answer") from error
            if not isinstance(page, dict):
                raise errors.Denial("the directory refused the lookup")
            found.extend(emails(page))
            token = str(page.get("nextPageToken") or "")
            if not token:
                break
        return tuple(dict.fromkeys(found))

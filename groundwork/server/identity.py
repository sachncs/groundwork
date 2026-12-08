# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Identity: who is calling, named from each request's headers.

Every request names its caller before any tool runs. How depends on
what stands in front of the server:

- Bearer reads this server's own OAuth access token. User mode uses
  it, as does group mode when Cloud Run's invoker role guards the
  service and the server issues the tokens.
- Proxy reads the assertion Identity-Aware Proxy signs for each
  request in group mode, verifies it against IAP's public keys and
  the configured audience, and asks the directory for the caller's
  groups.
- Development names one configured principal for every request, in
  service mode, and only when it is explicitly enabled.

All three meet the Authenticator seam. The composition root chooses
one for the access mode; server.build serves this server's OAuth
endpoints only for Bearer.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.server import identity
    >>> ada = values.Principal(name="ada@example.com")
    >>> identity.Development(ada, enabled=True).authenticate({}).name
    'ada@example.com'
"""

import dataclasses
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol

import httpx
import jwt
from google.auth import exceptions
from google.oauth2 import id_token

from groundwork.core import errors
from groundwork.core import values
from groundwork.server import directory as directories
from groundwork.server import oauth

HEADER = "x-goog-iap-jwt-assertion"
KEYS = "https://www.gstatic.com/iap/verify/public_key-jwk"
ISSUER = "https://cloud.google.com/iap"
ROBOT = ".gserviceaccount.com"
LIFE = 3600.0

Verify = Callable[[str, str], Mapping[str, object]]


# The Authenticator protocol states its contract in docstrings, so its
# stub documents a return its body cannot show.
# pylint: disable=redundant-returns-doc


class Authenticator(Protocol):
    """Names the caller of one request.

    Contract:
        authenticate reads only the request's headers, by lower-case
        name. It returns a principal only for a request that carries
        proof the authenticator trusts, or for every request once a
        development authenticator is explicitly enabled; otherwise it
        raises Denial. It decides nothing else: what the principal
        may see and run is decided by access and credentials.
    """

    def authenticate(self, headers: Mapping[str, str]) -> values.Principal:
        """Names the caller.

        Args:
            headers: The request's headers, by lower-case name.

        Returns:
            The principal the request speaks for.

        Raises:
            groundwork.core.errors.Denial: The request does not prove
                who is calling.
        """
        ...


class Bearer:
    """Names callers from this server's own OAuth access tokens.

    Attributes:
        authority: Validates the tokens this server issued.
    """

    def __init__(self, authority: oauth.Authority) -> None:
        """Creates the authenticator.

        Args:
            authority: Validates the tokens this server issued.
        """
        self.authority = authority

    def authenticate(self, headers: Mapping[str, str]) -> values.Principal:
        """Names the caller from the Authorization header.

        Args:
            headers: The request's headers, by lower-case name.

        Returns:
            The principal the token speaks for.

        Raises:
            groundwork.core.errors.Denial: There is no bearer token,
                or the authority refuses it.
        """
        scheme, _, token = headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise errors.Denial("a bearer token is required")
        return self.authority.validate(token.strip())


@dataclasses.dataclass(frozen=True, slots=True)
class Response:
    """An HTTP response, as google-auth's transport presents one.

    Attributes:
        status: The HTTP status code.
        data: The body.
        headers: The response headers.
    """

    status: int
    # google-auth reads the body by this name.
    data: bytes  # pylint: disable=disallowed-name
    headers: Mapping[str, str] = dataclasses.field(default_factory=dict)


class Keys:
    """Verifies IAP assertions against IAP's public keys.

    The keys are fetched over httpx and reused for an hour, so a
    request costs no fetch while they are fresh.

    Attributes:
        get: Sends a GET request, as httpx.get does.
        clock: Reads a monotonic time in seconds.
        life: Seconds fetched keys are reused.
        kept: The last good answer, with its URL and when it came.
    """

    def __init__(
        self,
        get: Callable[..., Any] = httpx.get,
        clock: Callable[[], float] = time.monotonic,
        life: float = LIFE,
    ) -> None:
        """Creates the verifier.

        Args:
            get: Sends a GET request; defaults to httpx.get.
            clock: Reads a monotonic time in seconds.
            life: Seconds fetched keys are reused.
        """
        self.get = get
        self.clock = clock
        self.life = life
        self.kept: tuple[str, float, Response] | None = None

    def fetch(self, url: str, method: str = "GET", **options: Any) -> Response:
        """Fetches a URL for google-auth, reusing a recent answer.

        google-auth calls this as its transport request, and only to
        read keys. Side effect: a good answer is kept for life
        seconds.

        Args:
            url: The URL.
            method: The HTTP method; only GET is sent.
            **options: The body, headers and timeout google-auth may
                pass; a key fetch needs none.

        Returns:
            The response.

        Raises:
            groundwork.core.errors.Denial: The method is not GET.
        """
        del options  # Unused: a key fetch sends nothing.
        if method != "GET":
            raise errors.Denial("only keys are fetched")
        now = self.clock()
        if (
            self.kept is not None
            and self.kept[0] == url
            and now - self.kept[1] < self.life
        ):
            return self.kept[2]
        reply = self.get(url, timeout=10.0)
        response = Response(
            reply.status_code, reply.content, dict(reply.headers)
        )
        if reply.status_code == 200:
            self.kept = (url, now, response)
        return response

    def verify(self, token: str, audience: str) -> Mapping[str, object]:
        """Checks an assertion's signature, audience and expiry.

        Args:
            token: The assertion IAP signed.
            audience: The audience it must name.

        Returns:
            The verified claims.

        Raises:
            groundwork.core.errors.Denial: The assertion is malformed,
                expired, for another audience, signed by a key IAP
                does not publish, or the keys could not be fetched.
        """
        # google-auth types its transport as a class; fetch is one
        # structurally.
        request: Any = self.fetch
        try:
            claims = id_token.verify_token(
                token, request, audience=audience, certs_url=KEYS
            )
        except (
            ValueError,
            exceptions.GoogleAuthError,
            jwt.PyJWTError,
            httpx.HTTPError,
        ) as error:
            raise errors.Denial("invalid IAP assertion") from error
        return dict(claims)


class Proxy:
    """Names callers from the assertion Identity-Aware Proxy signs.

    Attributes:
        audience: The audience IAP signs for this service, such as
            "/projects/NUMBER/locations/REGION/services/NAME".
        directory: Finds the caller's groups.
        verify: Checks an assertion for an audience and returns its
            claims, raising Denial when it fails.
    """

    def __init__(
        self,
        audience: str,
        directory: directories.Directory,
        verify: Verify | None = None,
    ) -> None:
        """Creates the authenticator.

        Args:
            audience: The audience IAP signs for this service.
            directory: Finds the caller's groups.
            verify: Checks an assertion for an audience; defaults to
                Keys().verify, against IAP's public keys.

        Raises:
            groundwork.core.errors.Invalid: The audience is empty.
        """
        if not audience:
            raise errors.Invalid("IAP needs the audience it signs for")
        self.audience = audience
        self.directory = directory
        self.verify = verify or Keys().verify

    def authenticate(self, headers: Mapping[str, str]) -> values.Principal:
        """Names the caller from the IAP assertion header.

        Args:
            headers: The request's headers, by lower-case name.

        Returns:
            The caller named by the assertion's email, with the
            groups the directory finds.

        Raises:
            groundwork.core.errors.Denial: The assertion is missing,
                fails verification, comes from another issuer or
                audience, or names no email; or the directory failed.
        """
        assertion = headers.get(HEADER, "").strip()
        if not assertion:
            raise errors.Denial("an IAP assertion is required")
        claims = self.verify(assertion, self.audience)
        email = claims.get("email")
        expiry = claims.get("exp")
        if (
            claims.get("iss") != ISSUER
            or claims.get("aud") != self.audience
            or not isinstance(expiry, (int, float))
            or not isinstance(email, str)
            or not email
        ):
            raise errors.Denial("invalid IAP assertion")
        return values.Principal(
            name=email,
            human=not email.endswith(ROBOT),
            groups=self.directory.groups(email),
        )


class Development:
    """Names one configured principal for every request.

    It serves development and evaluation in service mode, where no
    proxy or OAuth stands in front of the server. It refuses every
    request unless explicitly enabled.

    Attributes:
        principal: The principal every request speaks for.
        enabled: True only when development callers were explicitly
            allowed.
    """

    def __init__(
        self, principal: values.Principal, enabled: bool = False
    ) -> None:
        """Creates the authenticator.

        Args:
            principal: The principal every request speaks for.
            enabled: Must be True for any request to be accepted.
        """
        self.principal = principal
        self.enabled = enabled

    def authenticate(self, headers: Mapping[str, str]) -> values.Principal:
        """Names the configured principal, when enabled.

        Args:
            headers: The request's headers; unused.

        Returns:
            The configured principal.

        Raises:
            groundwork.core.errors.Denial: Development callers are not
                enabled.
        """
        del headers  # Unused: every request is the same caller.
        if not self.enabled:
            raise errors.Denial("development callers are not enabled")
        return self.principal

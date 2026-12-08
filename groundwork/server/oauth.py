# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""OAuth: the authorization server in front of the MCP endpoint.

An MCP client finds this server's protected resource metadata, then
starts OAuth at the authorize endpoint. The server sends the user to
Google sign-in for the read-only scopes, keeps the Google refresh
token it gets back in the vault, and gives the client a token of its
own: an HS256 JWT whose audience is this server. Every MCP request
is then checked by validate. A Google token, or any token this server
did not sign, is refused, so a client's token is never passed on.

Clients register themselves (RFC 7591) and get a client ID that is a
signed token listing their redirect URIs, so registration needs no
storage; only loopback and configured redirect URIs may register. The
pending request travels to Google and back inside a signed state
token, and the authorization code is a signed, short-lived token bound
to the client's PKCE challenge. Each code carries a random identifier
that Spent claims when the code is redeemed, so a code works once.

Endpoints take the request's parameters and return a Reply, so this
module knows nothing of the HTTP framework.

Typical use:

    >>> import time
    >>> from groundwork.core import values
    >>> from groundwork.server import oauth
    >>> config = oauth.Config(url="https://mcp.example.com",
    ...                       secret="s" * 32, client="google-client")
    >>> authority = oauth.Authority(config, None, None, time.time)
    >>> token = authority.issue(values.Principal(name="ada@example.com"))
    >>> authority.validate(token).name
    'ada@example.com'
    >>> authority.resource()["resource"]
    'https://mcp.example.com/mcp'
"""

import dataclasses
import datetime
import hashlib
import secrets
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

import httpx
from google.api_core import exceptions

from groundwork.core import errors
from groundwork.core import values
from groundwork.credentials import scopes
from groundwork.credentials import vault as vaults
from groundwork.server import tokens

ENDPOINT = "/mcp"
AUTHORIZE = "/authorize"
CALLBACK = "/callback"
TOKEN = "/token"
REGISTER = "/register"
# How often a contended Firestore create is tried, and the base pause
# between tries, in seconds.
ATTEMPTS = 5
PAUSE = 0.05
RESOURCE = "/.well-known/oauth-protected-resource"
METADATA = "/.well-known/oauth-authorization-server"
SIGNIN = "https://accounts.google.com/o/oauth2/v2/auth"
EXCHANGE = "https://oauth2.googleapis.com/token"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
SCOPES = ("openid", "email", *scopes.READONLY)
LIFETIME = 3600
PENDING = 600
CODE = 300
RENEWAL = 30 * 24 * 3600
TENURE = 365 * 24 * 3600
URIS = 10
LENGTH = 32
LOOPBACK = ("localhost", "127.0.0.1", "::1")


# The Claims protocol states its contract in docstrings, so its stub
# documents a return its body cannot show.
# pylint: disable=redundant-returns-doc


class Claims(Protocol):
    """Where the identifiers of redeemed codes are recorded.

    Contract:
        claim is atomic: of any number of concurrent claims of one
        key, exactly one returns True. A claim may be forgotten only
        after its expiry, when the code it records is dead anyway.
    """

    def claim(self, key: str, expiry: float) -> bool:
        """Records a key unless it is already recorded.

        Args:
            key: The code's identifier.
            expiry: When the code expires, in seconds since the epoch.

        Returns:
            True when this call recorded the key first.
        """
        ...


class Spent:
    """Remembers which authorization codes were already redeemed.

    Attributes:
        store: Records claimed code identifiers atomically.
    """

    def __init__(self, store: Claims) -> None:
        """Creates the record.

        Args:
            store: Records claimed code identifiers atomically.
        """
        self.store = store

    def spend(self, key: str, expiry: float) -> bool:
        """Spends a code, once.

        Args:
            key: The code's identifier.
            expiry: When the code expires, in seconds since the epoch.

        Returns:
            True the first time the code is spent, False after.
        """
        return bool(key) and self.store.claim(key, expiry)


class Collection:
    """A claims store over one Firestore collection.

    Each claim creates a document named by the key. Firestore's create
    fails when the document exists, which makes a claim atomic. The
    expiry field holds the code's expiry, for a Firestore TTL policy
    to delete spent records once they no longer matter.

    Attributes:
        reference: The Firestore collection reference.
    """

    def __init__(self, reference: Any) -> None:
        """Creates the store.

        Args:
            reference: A google.cloud.firestore CollectionReference.
        """
        self.reference = reference

    def claim(self, key: str, expiry: float) -> bool:
        """Creates the key's document unless it exists.

        Args:
            key: The code's identifier.
            expiry: When the code expires, in seconds since the epoch.

        Firestore aborts creates that contend for the same document. An
        aborted create is retried a few times, and then refused: the
        create succeeds for one caller only, so a retry either wins or
        finds the document already made.

        Returns:
            True when this call created the document.
        """
        moment = datetime.datetime.fromtimestamp(expiry, datetime.timezone.utc)
        for attempt in range(ATTEMPTS):
            try:
                self.reference.document(key).create({"expiry": moment})
            except exceptions.AlreadyExists:
                return False
            except exceptions.Aborted:
                time.sleep(PAUSE * (attempt + 1))
                continue
            return True
        return False


def collection(name: str, project: str | None = None) -> Collection:
    """Builds the claims store over a real Firestore collection.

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


def nobody(name: str) -> tuple[str, ...]:
    """Finds no groups for anyone; the default directory.

    Args:
        name: The principal's email.

    Returns:
        No groups.
    """
    del name  # Unused: no directory is configured.
    return ()


@dataclasses.dataclass(frozen=True, slots=True)
class Config:
    """The server's identity as an authorization server.

    Attributes:
        url: This server's public base URL, without a trailing
            slash. It is the issuer; the MCP endpoint under it is the
            audience of every token.
        secret: The HS256 signing key, at least 32 bytes.
        client: The server's Google OAuth client ID.
        redirects: The client redirect URIs allowed besides loopback
            addresses, which are always allowed.
        lifetime: Seconds an access token lives, at most 3600.
    """

    url: str
    secret: str
    client: str
    redirects: tuple[str, ...] = ()
    lifetime: int = LIFETIME


@dataclasses.dataclass(frozen=True, slots=True)
class Grant:
    """What Google returned for an authorization code.

    Attributes:
        email: The verified email of the user who signed in.
        refresh: The Google refresh token, if Google sent one.
    """

    email: str
    refresh: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Reply:
    """The answer to one OAuth request, independent of HTTP framework.

    Attributes:
        status: The HTTP status code.
        location: Where to redirect, for a redirect reply.
        body: The JSON body, for any other reply.
    """

    status: int
    location: str | None = None
    body: Mapping[str, object] = dataclasses.field(default_factory=dict)


def challenge(verifier: str) -> str:
    """Computes the S256 PKCE challenge of a code verifier.

    Args:
        verifier: The client's code verifier.

    Returns:
        The base64url SHA-256 of the verifier, without padding.
    """
    return tokens.encode(hashlib.sha256(verifier.encode("ascii")).digest())


def extend(url: str, fields: Mapping[str, str]) -> str:
    """Adds query parameters to a URL that may already have some.

    Args:
        url: The URL.
        fields: The parameters to add.

    Returns:
        The URL with the parameters appended.
    """
    joiner = "&" if urllib.parse.urlsplit(url).query else "?"
    return url + joiner + urllib.parse.urlencode(fields)


def refusal(code: str, reason: str) -> Reply:
    """Builds an OAuth error reply that cannot be redirected.

    Args:
        code: The OAuth error code, such as "invalid_request".
        reason: A short explanation.

    Returns:
        A 400 reply with the error in its JSON body.
    """
    return Reply(400, body={"error": code, "error_description": reason})


class Google:
    """Exchanges a Google authorization code for the user's grant.

    The ID token comes straight from Google's token endpoint over
    TLS, so its claims are read without checking its signature, as
    OpenID Connect permits; its issuer and audience are still checked.

    Attributes:
        client: The server's Google OAuth client ID.
        secret: The server's Google OAuth client secret.
        post: Sends a form POST, as httpx.post does.
    """

    def __init__(
        self,
        client: str,
        secret: str,
        post: Callable[..., Any] = httpx.post,
    ) -> None:
        """Creates the exchange.

        Args:
            client: The Google OAuth client ID.
            secret: The Google OAuth client secret.
            post: Sends a form POST; defaults to httpx.post.
        """
        self.client = client
        self.secret = secret
        self.post = post

    def exchange(self, code: str, redirect: str) -> Grant:
        """Trades an authorization code for the user's grant.

        Args:
            code: The code Google sent to the callback.
            redirect: The callback URL the code was issued for.

        Returns:
            The user's verified email and refresh token.

        Raises:
            groundwork.core.errors.Denial: Google refused the code, or
                the ID token is not for this client or has no
                verified email.
        """
        response = self.post(
            EXCHANGE,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": self.client,
                "client_secret": self.secret,
                "redirect_uri": redirect,
            },
            timeout=10.0,
        )
        if response.status_code != 200:
            raise errors.Denial("Google refused the authorization code")
        body = response.json()
        claims = tokens.payload(str(body.get("id_token", "")))
        email = claims.get("email")
        if (
            claims.get("iss") not in ISSUERS
            or claims.get("aud") != self.client
            or claims.get("email_verified") is not True
            or not isinstance(email, str)
            or not email
        ):
            raise errors.Denial("Google did not vouch for a verified email")
        refresh = body.get("refresh_token")
        return Grant(email=email, refresh=refresh if refresh else None)


class Authority:
    """The authorization-server facade and token validator.

    Attributes:
        config: The server's identity.
        vault: Where users' Google refresh tokens are kept.
        exchange: Trades a Google code and callback URL for a Grant.
        clock: Reads the current time in seconds since the epoch.
        directory: Finds the groups of a user by email.
        spent: Records redeemed codes, so each works once.
        key: The signing key as bytes.
        audience: The MCP endpoint URL, the audience of every token.
    """

    def __init__(
        self,
        config: Config,
        vault: vaults.Vault | None,
        exchange: Callable[[str, str], Grant] | None,
        clock: Callable[[], float] = time.time,
        directory: Callable[[str], Sequence[str]] = nobody,
        spent: Spent | None = None,
    ) -> None:
        """Creates the facade.

        Args:
            config: The server's identity.
            vault: Where refresh tokens are kept; None when the
                server only validates tokens.
            exchange: Trades a Google code for a Grant, such as
                Google.exchange; None when the server only validates.
            clock: Reads the current time in seconds.
            directory: Finds a user's groups by email.
            spent: Records redeemed codes; None refuses every code,
                since single use could not be enforced.

        Raises:
            groundwork.core.errors.Invalid: The secret is shorter than
                32 bytes, the lifetime is not 1 to 3600 seconds, or the
                URL is not HTTPS outside loopback.
        """
        self.key = config.secret.encode("utf-8")
        if len(self.key) < LENGTH:
            raise errors.Invalid("the signing secret needs 32 bytes")
        if not 0 < config.lifetime <= LIFETIME:
            raise errors.Invalid("token lifetime must be 1 to 3600 seconds")
        parts = urllib.parse.urlsplit(config.url)
        if parts.scheme != "https" and parts.hostname not in LOOPBACK:
            raise errors.Invalid("the server URL must use https")
        self.config = config
        self.vault = vault
        self.exchange = exchange
        self.clock = clock
        self.directory = directory
        self.spent = spent
        self.audience = config.url.rstrip("/") + ENDPOINT

    def resource(self) -> dict[str, object]:
        """Describes this server as an OAuth protected resource.

        Returns:
            The RFC 9728 Protected Resource Metadata.
        """
        return {
            "resource": self.audience,
            "authorization_servers": [self.config.url],
            "bearer_methods_supported": ["header"],
        }

    def metadata(self) -> dict[str, object]:
        """Describes this server as an OAuth authorization server.

        Returns:
            The RFC 8414 Authorization Server Metadata.
        """
        issuer = self.config.url
        return {
            "issuer": issuer,
            "authorization_endpoint": issuer + AUTHORIZE,
            "token_endpoint": issuer + TOKEN,
            "registration_endpoint": issuer + REGISTER,
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
        }

    def sign(self, use: str, life: int, claims: Mapping[str, object]) -> str:
        """Signs a token of one use for this server.

        Args:
            use: "access", "refresh", "state", "code" or "client";
                a token is accepted only for its own use.
            life: Seconds until it expires.
            claims: The claims particular to the token.

        Returns:
            The token.
        """
        now = int(self.clock())
        return tokens.sign(
            {
                **claims,
                "iss": self.config.url,
                "aud": self.audience,
                "iat": now,
                "exp": now + life,
                "use": use,
            },
            self.key,
        )

    def read(self, token: str, use: str) -> dict[str, object]:
        """Checks a token this server signed and reads its claims.

        Args:
            token: The token.
            use: The use it must have been signed for.

        Returns:
            The claims.

        Raises:
            groundwork.core.errors.Denial: The signature, issuer,
                audience, use or expiry is wrong.
        """
        claims = tokens.verify(token, self.key)
        expiry = claims.get("exp")
        if (
            claims.get("iss") != self.config.url
            or claims.get("aud") != self.audience
            or claims.get("use") != use
            or not isinstance(expiry, (int, float))
            or isinstance(expiry, bool)
            or self.clock() >= expiry
        ):
            raise errors.Denial("invalid token")
        return claims

    def issue(self, principal: values.Principal) -> str:
        """Issues an access token for a principal.

        Args:
            principal: The user the token speaks for.

        Returns:
            An HS256 JWT whose subject is the principal's email.
        """
        return self.sign(
            "access",
            self.config.lifetime,
            {"sub": principal.name, "groups": list(principal.groups)},
        )

    def validate(self, token: str) -> values.Principal:
        """Checks an access token and names the caller it speaks for.

        Args:
            token: The bearer token from the request.

        Returns:
            The principal.

        Raises:
            groundwork.core.errors.Denial: The token was not signed by
                this server for access to it, or has expired. Raw
                Google tokens always fail here.
        """
        return self.principal(self.read(token, "access"))

    def principal(self, claims: Mapping[str, object]) -> values.Principal:
        """Reads the principal a verified token speaks for.

        Args:
            claims: The verified claims.

        Returns:
            The principal, with the groups the token lists.

        Raises:
            groundwork.core.errors.Denial: The token names no subject.
        """
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise errors.Denial("invalid token")
        groups = claims.get("groups")
        listed = groups if isinstance(groups, list) else []
        return values.Principal(
            name=subject, groups=tuple(str(group) for group in listed)
        )

    def allowed(self, redirect: str) -> bool:
        """Reports whether a client may receive codes at a URI.

        Args:
            redirect: The client's redirect URI.

        Returns:
            True for a configured URI, or an http URI on a loopback
            host, which native clients use with any port.
        """
        if redirect in self.config.redirects:
            return True
        parts = urllib.parse.urlsplit(redirect)
        return parts.scheme == "http" and parts.hostname in LOOPBACK

    def register(self, fields: Mapping[str, object]) -> Reply:
        """Registers a public client (RFC 7591), without storage.

        Args:
            fields: The client metadata, as parsed JSON.

        Returns:
            A 201 reply whose client ID is a signed token listing the
            redirect URIs, or an error reply.
        """
        listed = fields.get("redirect_uris")
        if (
            not isinstance(listed, list)
            or not 0 < len(listed) <= URIS
            or not all(isinstance(uri, str) for uri in listed)
        ):
            return refusal("invalid_client_metadata", "list redirect_uris")
        redirects = [str(uri) for uri in listed]
        if not all(self.allowed(uri) for uri in redirects):
            return refusal(
                "invalid_redirect_uri",
                "only loopback or allowed redirect URIs may register",
            )
        return Reply(
            201,
            body={
                "client_id": self.sign(
                    "client", TENURE, {"redirects": redirects}
                ),
                "client_id_issued_at": int(self.clock()),
                "redirect_uris": redirects,
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )

    def redirects(self, client: str) -> tuple[str, ...]:
        """Reads the redirect URIs a client ID was registered with.

        Args:
            client: The client ID, a token register signed.

        Returns:
            The registered URIs, or none when the ID is not one this
            server issued, has expired or was altered.
        """
        try:
            listed = self.read(client, "client").get("redirects")
        except errors.Denial:
            return ()
        return (
            tuple(str(uri) for uri in listed or ())
            if isinstance(listed, list)
            else ()
        )

    def authorize(self, fields: Mapping[str, str]) -> Reply:
        """Starts sign-in: sends the user to Google for consent.

        Args:
            fields: The authorization request's query parameters.

        Returns:
            A redirect to Google sign-in with offline access and the
            read-only scopes, or an error reply.
        """
        client = fields.get("client_id", "")
        redirect = fields.get("redirect_uri", "")
        if redirect not in self.redirects(client) or not self.allowed(
            redirect
        ):
            return refusal("invalid_request", "unknown client or redirect")
        state = fields.get("state", "")
        failure = None
        if fields.get("response_type") != "code":
            failure = "unsupported_response_type"
        elif not fields.get("code_challenge") or (
            fields.get("code_challenge_method") != "S256"
        ):
            failure = "invalid_request"
        elif fields.get("resource", self.audience) != self.audience:
            failure = "invalid_target"
        if failure is not None:
            return Reply(
                302, location=extend(redirect, failed(failure, state))
            )
        pending = self.sign(
            "state",
            PENDING,
            {
                "client": client,
                "redirect": redirect,
                "challenge": fields["code_challenge"],
                "state": state,
                "jti": secrets.token_urlsafe(16),
            },
        )
        query = {
            "client_id": self.config.client,
            "redirect_uri": self.config.url + CALLBACK,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": pending,
        }
        return Reply(302, location=extend(SIGNIN, query))

    def callback(self, fields: Mapping[str, str]) -> Reply:
        """Finishes sign-in: keeps the grant and returns a code.

        Side effect: the user's Google refresh token is sealed into
        the vault, replacing any earlier one, and the state's
        identifier is claimed, so one sign-in finishes at most once.

        Args:
            fields: The query parameters Google redirected with.

        Returns:
            A redirect to the client with this server's code, or an
            error reply.
        """
        try:
            pending = self.read(fields.get("state", ""), "state")
        except errors.Denial:
            return refusal("invalid_request", "unknown or expired state")
        redirect, state = str(pending["redirect"]), str(pending["state"])
        if self.exchange is None or self.vault is None:
            return refusal("server_error", "sign-in is not configured")
        expiry = pending["exp"]
        if (
            self.spent is None
            or not isinstance(expiry, (int, float))
            or not self.spent.spend(str(pending.get("jti", "")), expiry)
        ):
            return refusal("invalid_request", "the state was already used")
        if "code" not in fields:
            return Reply(
                302, location=extend(redirect, failed("access_denied", state))
            )
        try:
            grant = self.exchange(fields["code"], self.config.url + CALLBACK)
        except errors.Denial:
            return Reply(
                302, location=extend(redirect, failed("access_denied", state))
            )
        principal = values.Principal(
            name=grant.email, groups=tuple(self.directory(grant.email))
        )
        if grant.refresh is not None:
            self.vault.keep(principal, grant.refresh)
        code = self.sign(
            "code",
            CODE,
            {
                "sub": principal.name,
                "groups": list(principal.groups),
                "client": pending["client"],
                "redirect": redirect,
                "challenge": pending["challenge"],
                "jti": secrets.token_urlsafe(16),
            },
        )
        answer = {"code": code, "state": state} if state else {"code": code}
        return Reply(302, location=extend(redirect, answer))

    def token(self, fields: Mapping[str, str]) -> Reply:
        """Issues tokens for a code or a refresh token.

        Args:
            fields: The token request's form fields.

        Returns:
            The access token, its type, lifetime and a refresh
            token, or an OAuth error reply.
        """
        kind = fields.get("grant_type")
        try:
            if kind == "authorization_code":
                principal = self.redeem(fields)
            elif kind == "refresh_token":
                principal = self.renew(fields.get("refresh_token", ""))
            else:
                return refusal("unsupported_grant_type", "unknown grant")
        except errors.Denial as error:
            return refusal("invalid_grant", str(error))
        refresh = self.sign(
            "refresh",
            RENEWAL,
            {
                "sub": principal.name,
                "groups": list(principal.groups),
                "jti": secrets.token_urlsafe(16),
            },
        )
        return Reply(
            200,
            body={
                "access_token": self.issue(principal),
                "token_type": "Bearer",
                "expires_in": self.config.lifetime,
                "refresh_token": refresh,
            },
        )

    def redeem(self, fields: Mapping[str, str]) -> values.Principal:
        """Checks an authorization code against the PKCE verifier.

        Args:
            fields: The token request's form fields.

        Returns:
            The principal the code was issued for.

        Side effect: the code's identifier is claimed, so the code
        cannot be redeemed again.

        Raises:
            groundwork.core.errors.Denial: The code is invalid,
                expired or already used, or the client, redirect or
                verifier differs from the authorization request.
        """
        claims = self.read(fields.get("code", ""), "code")
        verifier = fields.get("code_verifier", "")
        if (
            fields.get("client_id", claims["client"]) != claims["client"]
            or fields.get("redirect_uri") != claims["redirect"]
            or not verifier
            or challenge(verifier) != claims["challenge"]
        ):
            raise errors.Denial("the code does not match this request")
        expiry = claims["exp"]
        if (
            self.spent is None
            or not isinstance(expiry, (int, float))
            or not self.spent.spend(str(claims.get("jti", "")), expiry)
        ):
            raise errors.Denial("the code was already used")
        return self.principal(claims)

    def renew(self, token: str) -> values.Principal:
        """Checks a refresh token and that the user's grant remains.

        A refresh token is used once: its identifier is claimed, and
        the reply carries a new one, so a stolen token works at most
        once and reuse is refused. The user's groups are looked up
        again rather than read from the token, so a user removed
        from a group loses its access at the next refresh.

        Args:
            token: The refresh token this server issued.

        Returns:
            The principal it speaks for, with its groups now.

        Raises:
            groundwork.core.errors.Denial: The token is invalid,
                expired or already used, no store records used
                tokens, or the user's Google grant was revoked.
        """
        claims = self.read(token, "refresh")
        expiry = claims["exp"]
        if (
            self.spent is None
            or not isinstance(expiry, (int, float))
            or not self.spent.spend(str(claims.get("jti", "")), expiry)
        ):
            raise errors.Denial("the refresh token was already used")
        name = self.principal(claims).name
        principal = values.Principal(
            name=name, groups=tuple(self.directory(name))
        )
        if self.vault is not None:
            self.vault.fetch(principal)
        return principal


def failed(code: str, state: str) -> dict[str, str]:
    """Builds the query of an error redirect to the client.

    Args:
        code: The OAuth error code.
        state: The client's state, echoed back when it sent one.

    Returns:
        The query parameters.
    """
    return {"error": code, "state": state} if state else {"error": code}

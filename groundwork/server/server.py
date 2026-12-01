# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Server: the tools over MCP, behind this server's own OAuth.

build() registers the six tools under one-word names, publishes the
grounding rule as instructions and as a resource, and mounts the
OAuth endpoints. Every MCP request must carry a bearer token this
server issued: the SDK refuses a request without one, pointing the
client at the protected resource metadata, and each tool reads its
caller from the token again through the authority's validate.

web() turns the app into a stateless streamable HTTP application, so
any number of instances can serve behind a load balancer.

This is the only module that calls the MCP SDK.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.server import server
    >>> server.plain({"tier": values.Tier.HUMAN, "rows": ((1,),)})
    {'tier': 'human-reviewed', 'rows': [[1]]}
"""

import dataclasses
import datetime
import decimal
import enum
import json
import types
import urllib.parse
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import anyio
from mcp.server import mcpserver
from mcp.server import transport_security
from mcp.server.auth import provider
from mcp.server.auth import settings
from mcp.server.mcpserver import exceptions
from starlette import applications
from starlette import requests
from starlette import responses

from groundwork.core import errors
from groundwork.core import values
from groundwork.server import grounding
from groundwork.server import oauth
from groundwork.server import tools

NAME = "groundwork"
TRANSPORT = "streamable-http"
RULE = "groundwork://grounding"
STORE = {"Cache-Control": "no-store"}
NOTE = " Numbers in an answer must come from receipts; see the rule."
DESCRIPTIONS = (
    (
        "search",
        "Finds the concepts you may see that best answer a query, with"
        " each one's trust tier, status and staleness. kinds keeps only"
        " some OKF types; source keeps concepts bound to one source.",
    ),
    (
        "concept",
        "Reads one concept: frontmatter, body, binding, trust tier and"
        " conflicting concepts. Call it before using data on a concept.",
    ),
    (
        "related",
        "Lists the concepts a concept links to, up to depth 2, with the"
        " text of each link.",
    ),
    (
        "metric",
        "Runs a certified metric with named parameters and its attester."
        " Returns rows, receipts and whether the result is attested." + NOTE,
    ),
    (
        "query",
        "Runs a read-only statement on a named source as you: SQL for"
        " BigQuery, a filter with a window for logs, a path for storage."
        + NOTE,
    ),
    (
        "about",
        "Describes the bundle: its SHA, OKF version and concept counts.",
    ),
)


def plain(value: object) -> Any:
    """Turns a result into JSON-ready values.

    Args:
        value: A dataclass, enum, mapping, sequence, moment, decimal or
            scalar, nested in any way.

    Returns:
        Dictionaries, lists, text, numbers, booleans and None. Enums
        give their value, moments their ISO text, and decimals their
        exact text.
    """
    if isinstance(value, enum.Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: plain(getattr(value, field.name))
            for field in dataclasses.fields(value)
        }
    if isinstance(value, Mapping):
        return {str(key): plain(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(entry) for entry in value]
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if value is None or isinstance(value, (str, int, float)):
        return value
    return str(value)


def caller(
    context: mcpserver.Context, authority: oauth.Authority
) -> values.Principal:
    """Names the caller of a tool from the request's bearer token.

    Args:
        context: The SDK's request context.
        authority: Validates the token.

    Returns:
        The principal the token speaks for.

    Raises:
        groundwork.core.errors.Denial: The request carries no valid
            token, or did not come over HTTP.
    """
    request = context.request_context.request
    header = ""
    if isinstance(request, requests.Request):
        header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise errors.Denial("a bearer token is required")
    return authority.validate(token.strip())


def answer(
    context: mcpserver.Context,
    authority: oauth.Authority,
    work: Callable[[values.Principal], object],
) -> dict[str, Any]:
    """Runs one tool as its caller and shapes the result.

    Args:
        context: The SDK's request context.
        authority: Validates the caller's token.
        work: The tool's logic, given the caller.

    Returns:
        The result as a JSON object.

    Raises:
        mcp.server.mcpserver.exceptions.ToolError: The caller is not
            authenticated, or the tool refused; the message is the
            reason, and hidden concepts read as not found.
    """
    try:
        found = plain(work(caller(context, authority)))
    except errors.Error as error:
        raise exceptions.ToolError(str(error)) from error
    return found if isinstance(found, dict) else {"result": found}


def verifier(authority: oauth.Authority) -> Any:
    """Adapts the authority to the SDK's token verifier.

    Args:
        authority: Validates tokens.

    Returns:
        An object whose verify_token coroutine accepts exactly the
        tokens the authority validates.
    """

    async def check(token: str) -> provider.AccessToken | None:
        """Validates one bearer token for the SDK.

        Args:
            token: The bearer token.

        Returns:
            The SDK's view of the token, or None when it is invalid.
        """
        try:
            principal = authority.validate(token)
        except errors.Denial:
            return None
        return provider.AccessToken(
            token=token,
            client_id=NAME,
            scopes=[],
            resource=authority.audience,
            subject=principal.name,
        )

    return types.SimpleNamespace(verify_token=check)


def register(
    app: mcpserver.MCPServer, toolbox: tools.Tools, authority: oauth.Authority
) -> None:
    """Registers the six tools under one-word names.

    Args:
        app: The MCP app.
        toolbox: The tool logic.
        authority: Validates each caller's token.
    """

    def search(
        context: mcpserver.Context,
        query: str,
        kinds: list[str] | None = None,
        source: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Finds visible concepts.

        Args:
            context: The request context.
            query: Free text, a concept ID or an asset name.
            kinds: The OKF types to keep.
            source: The source a bound concept must come from.
            limit: The most hits to return.

        Returns:
            The hits.
        """
        return answer(
            context,
            authority,
            lambda principal: {
                "hits": toolbox.search(principal, query, kinds, source, limit)
            },
        )

    def concept(context: mcpserver.Context, path: str) -> dict[str, Any]:
        """Reads one visible concept.

        Args:
            context: The request context.
            path: The concept ID.

        Returns:
            The concept.
        """
        return answer(
            context,
            authority,
            lambda principal: toolbox.concept(principal, path),
        )

    def related(
        context: mcpserver.Context, path: str, depth: int = 2
    ) -> dict[str, Any]:
        """Lists linked visible concepts.

        Args:
            context: The request context.
            path: The concept ID.
            depth: How many links to follow.

        Returns:
            The linked concepts.
        """
        return answer(
            context,
            authority,
            lambda principal: {
                "related": toolbox.related(principal, path, depth)
            },
        )

    def metric(
        context: mcpserver.Context,
        path: str,
        parameters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Runs a metric and its attester.

        Args:
            context: The request context.
            path: The metric's concept ID.
            parameters: The parameter values, by name.

        Returns:
            The rows, receipts and attestation.
        """
        return answer(
            context,
            authority,
            lambda principal: toolbox.metric(
                principal, path, parameters or {}
            ),
        )

    def query(
        context: mcpserver.Context, source: str, statement: str
    ) -> dict[str, Any]:
        """Runs a read-only statement on a source.

        Args:
            context: The request context.
            source: The source name.
            statement: The SQL, log filter or object path.

        Returns:
            The receipt.
        """
        return answer(
            context,
            authority,
            lambda principal: toolbox.query(principal, source, statement),
        )

    def about(context: mcpserver.Context) -> dict[str, Any]:
        """Describes the bundle.

        Args:
            context: The request context.

        Returns:
            The summary.
        """
        return answer(context, authority, toolbox.about)

    functions: dict[str, Callable[..., dict[str, Any]]] = {
        "search": search,
        "concept": concept,
        "related": related,
        "metric": metric,
        "query": query,
        "about": about,
    }
    for name, description in DESCRIPTIONS:
        app.add_tool(functions[name], name=name, description=description)


def endpoint(
    act: Callable[[Mapping[str, str]], oauth.Reply],
) -> Callable[[requests.Request], Awaitable[responses.Response]]:
    """Adapts one OAuth endpoint to an HTTP route.

    Args:
        act: The authority's endpoint method.

    Returns:
        The route's handler.
    """

    async def handle(request: requests.Request) -> responses.Response:
        """Reads the request's fields, acts, and writes the reply.

        Args:
            request: The HTTP request.

        Returns:
            A redirect, or a JSON reply that is never cached.
        """
        fields = dict(request.query_params)
        if request.method == "POST":
            body = (await request.body()).decode("utf-8", "replace")
            fields.update(urllib.parse.parse_qsl(body))
        reply = await anyio.to_thread.run_sync(act, fields)
        if reply.location is not None:
            return responses.RedirectResponse(
                reply.location, status_code=reply.status
            )
        return responses.JSONResponse(
            dict(reply.body), status_code=reply.status, headers=STORE
        )

    return handle


def enrol(
    act: Callable[[Mapping[str, object]], oauth.Reply],
) -> Callable[[requests.Request], Awaitable[responses.Response]]:
    """Adapts the registration endpoint, which takes JSON, to a route.

    Args:
        act: The authority's register method.

    Returns:
        The route's handler.
    """

    async def handle(request: requests.Request) -> responses.Response:
        """Reads the client metadata, registers, and writes the reply.

        Args:
            request: The HTTP request.

        Returns:
            The JSON reply, never cached.
        """
        try:
            fields = json.loads(await request.body())
        except ValueError:
            fields = None
        if not isinstance(fields, dict):
            reply = oauth.refusal("invalid_client_metadata", "send JSON")
        else:
            reply = await anyio.to_thread.run_sync(act, fields)
        return responses.JSONResponse(
            dict(reply.body), status_code=reply.status, headers=STORE
        )

    return handle


def document(
    describe: Callable[[], Mapping[str, object]],
) -> Callable[[requests.Request], Awaitable[responses.Response]]:
    """Adapts a metadata document to an HTTP route.

    Args:
        describe: Writes the document.

    Returns:
        The route's handler.
    """

    async def handle(request: requests.Request) -> responses.Response:
        """Serves the document.

        Args:
            request: The HTTP request; unused.

        Returns:
            The document as JSON.
        """
        del request  # Unused: the document is the same for everyone.
        return responses.JSONResponse(dict(describe()))

    return handle


def build(
    toolbox: tools.Tools,
    authority: oauth.Authority,
    transport: str = TRANSPORT,
) -> mcpserver.MCPServer:
    """Builds the MCP app.

    Args:
        toolbox: The tool logic.
        authority: Issues and validates this server's tokens.
        transport: Must be "streamable-http": only HTTP carries the
            bearer token every call is authorized by.

    Returns:
        The app, with the six tools, the grounding resource and the
        OAuth routes.

    Raises:
        groundwork.core.errors.Invalid: The transport is not
            streamable HTTP.
    """
    if transport != TRANSPORT:
        raise errors.Invalid(f"transport must be {TRANSPORT}")
    app: mcpserver.MCPServer = mcpserver.MCPServer(
        NAME,
        instructions=grounding.RULE,
        token_verifier=verifier(authority),
        auth=settings.AuthSettings.model_validate(
            {
                "issuer_url": authority.config.url,
                "resource_server_url": authority.audience,
                "validate_token_resource": False,
            }
        ),
    )
    register(app, toolbox, authority)

    def rule() -> str:
        """Reads the grounding rule.

        Returns:
            The rule, as Markdown.
        """
        return grounding.RULE

    app.resource(RULE, name="grounding", mime_type="text/markdown")(rule)
    routes = (
        (oauth.RESOURCE, ["GET"], document(authority.resource)),
        (oauth.METADATA, ["GET"], document(authority.metadata)),
        (oauth.AUTHORIZE, ["GET"], endpoint(authority.authorize)),
        (oauth.CALLBACK, ["GET"], endpoint(authority.callback)),
        (oauth.TOKEN, ["POST"], endpoint(authority.token)),
        (oauth.REGISTER, ["POST"], enrol(authority.register)),
    )
    for path, methods, handle in routes:
        app.custom_route(path, methods=methods)(handle)
    return app


def web(
    app: mcpserver.MCPServer, authority: oauth.Authority
) -> applications.Starlette:
    """Serves the app as stateless streamable HTTP.

    Only requests whose Host is the server's own host are served, to
    refuse DNS rebinding.

    Args:
        app: The app from build.
        authority: Names the server's public URL.

    Returns:
        The ASGI application, with the MCP endpoint at /mcp.
    """
    parts = urllib.parse.urlsplit(authority.config.url)
    security = transport_security.TransportSecuritySettings(
        allowed_hosts=[parts.netloc],
        allowed_origins=[f"{parts.scheme}://{parts.netloc}"],
    )
    return app.streamable_http_app(
        streamable_http_path=oauth.ENDPOINT,
        stateless_http=True,
        json_response=True,
        transport_security=security,
    )

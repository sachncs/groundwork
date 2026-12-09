# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Server: the tools over MCP, behind whoever names the caller.

build() registers the eleven tools under one-word names and publishes
the grounding rule as instructions and as a resource. It takes the
tools, or a callable that gives them on every call, so the tools can
be rebuilt while the app serves, as the mutation self-test does. An
authenticator from identity names each caller, and each tool reads
its caller through it again. With the Bearer authenticator, the
default, build also mounts this server's OAuth endpoints, and the SDK
refuses a request without a token this server issued, pointing the
client at the protected resource metadata. With any other, such as
IAP's or development's, no OAuth is served and web() puts a guard in
front of the app that refuses any request the authenticator refuses.

web() turns the app into a stateless streamable HTTP application, so
any number of instances can serve behind a load balancer.

A data call that finds a source drifted from the bundle answers with
the tools' stale hint, and the journal logs one drift line for the
watch job, without the caller's identity or statement.

Five of the tools are retrieval's own steps (context, expand, values,
joins and check), so an agent can drive retrieval itself instead of
taking one search's word for it. context runs the whole harness at
once and is the one to call first; the others look further. Each
answers with compact text that states the tokens it takes, so an
agent with a budget can count what it reads.

Tool results reach clients as JSON through plain(numbers=True).
Numbers stay JSON numbers, so an agent and the evaluation's grounding
read them as numbers; a table with decimal cells also carries their
exact text in a sibling "exact".

This is the only module that calls the MCP SDK.

Typical use:

    >>> import decimal
    >>> from groundwork.core import values
    >>> from groundwork.server import server
    >>> server.plain({"tier": values.Tier.HUMAN, "rows": ((1,),)})
    {'tier': 'human-reviewed', 'rows': [[1]]}
    >>> table = {"rows": ((decimal.Decimal("0.10"), "x"),)}
    >>> server.plain(table, numbers=True)
    {'rows': [[0.1, 'x']], 'exact': [['0.10', None]]}
    >>> server.plain(table)
    {'rows': [['0.10', 'x']]}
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
from starlette import types as asgi

from groundwork.core import errors
from groundwork.core import values
from groundwork.server import grounding
from groundwork.server import identity
from groundwork.server import journal as journals
from groundwork.server import oauth
from groundwork.server import tools

NAME = "groundwork"
TRANSPORT = "streamable-http"
RULE = "groundwork://grounding"
STORE = {"Cache-Control": "no-store"}
BODY = 16 * 1024
EXACT = "exact"
SAFE = 2**53
NOTE = " Numbers in an answer must come from receipts; see the rule."
COUNT = " The text ends by stating the tokens it takes."

Toolbox = Callable[[], tools.Tools]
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
    (
        "context",
        "Call this first, with the question in plain words. Returns the"
        " tables, columns, values and definitions that bear on it, then"
        " the schema of the tables they reach with their keys and joins,"
        " all within budget tokens (500 to 8000, 4000 by default). The"
        " other tools then look further." + COUNT,
    ),
    (
        "expand",
        "Follows a concept's links one step: the tables a definition"
        " reads, the tables a table joins, and its alternatives. One"
        " line per concept, with its kind, title and description." + COUNT,
    ),
    (
        "values",
        "Finds the columns that hold a value a text names, such as a"
        " place or a coded status in the question, from the values the"
        " data dictionary lists. One line per value and column." + COUNT,
    ),
    (
        "joins",
        "Finds the shortest join path that connects some tables, with"
        " the key columns of each join, and names any table no join"
        " reaches." + COUNT,
    ),
    (
        "check",
        "Compiles a candidate SQL query on a SQLite source as you,"
        " without reading a row, and names any column or table it does"
        " not know. Call it before query to fix a name." + COUNT,
    ),
)


def numeric(value: decimal.Decimal) -> int | float | str:
    """Turns a decimal into a JSON number.

    Args:
        value: The decimal, such as a BigQuery NUMERIC.

    Returns:
        An int when the value is whole and within 2**53, so it is
        exact in any JSON reader; else the nearest float. A NaN or
        infinity, which JSON cannot write, gives its text.
    """
    if not value.is_finite():
        return str(value)
    if value == value.to_integral_value() and abs(value) <= SAFE:
        return int(value)
    return float(value)


def exact(rows: object) -> list[list[str | None]] | None:
    """Writes the exact text of a table's decimal cells.

    Args:
        rows: A table's rows, each a sequence of cells.

    Returns:
        A table of the same shape holding each decimal cell's text and
        None elsewhere, or None when no cell is a decimal.
    """
    if not isinstance(rows, (list, tuple)) or not all(
        isinstance(row, (list, tuple)) for row in rows
    ):
        return None
    found = [
        [
            str(cell) if isinstance(cell, decimal.Decimal) else None
            for cell in row
        ]
        for row in rows
    ]
    return found if any(any(row) for row in found) else None


def shape(fields: Mapping[str, object], numbers: bool) -> dict[str, Any]:
    """Turns named fields into a JSON object.

    Args:
        fields: The fields, by name.
        numbers: True to write decimals as numbers; see plain.

    Returns:
        The fields made plain. With numbers, when the rows field holds
        decimals and no field is named "exact", their exact text is
        added under it.
    """
    shaped = {name: plain(entry, numbers) for name, entry in fields.items()}
    precise = exact(fields.get("rows")) if numbers else None
    if precise is not None and EXACT not in shaped:
        shaped[EXACT] = precise
    return shaped


def plain(value: object, numbers: bool = False) -> Any:
    """Turns a result into JSON-ready values.

    Args:
        value: A dataclass, enum, mapping, sequence, moment, decimal or
            scalar, nested in any way.
        numbers: True for MCP replies, where a decimal is a JSON
            number (see numeric) and an object whose rows hold
            decimals also carries their exact text (see shape). False
            keeps each decimal as its exact text, as evidence files
            do.

    Returns:
        Dictionaries, lists, text, numbers, booleans and None. Enums
        give their value and moments their ISO text.
    """
    if isinstance(value, enum.Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return shape(
            {
                field.name: getattr(value, field.name)
                for field in dataclasses.fields(value)
            },
            numbers,
        )
    if isinstance(value, Mapping):
        return shape(
            {str(key): entry for key, entry in value.items()}, numbers
        )
    if isinstance(value, (list, tuple)):
        return [plain(entry, numbers) for entry in value]
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return numeric(value) if numbers else str(value)
    if value is None or isinstance(value, (str, int, float)):
        return value
    return str(value)


def caller(
    context: mcpserver.Context, gate: identity.Authenticator
) -> values.Principal:
    """Names the caller of a tool from the request's headers.

    Args:
        context: The SDK's request context.
        gate: Names the caller from the headers.

    Returns:
        The principal the request speaks for.

    Raises:
        groundwork.core.errors.Denial: The authenticator refuses the
            request; a request that did not come over HTTP has no
            headers.
    """
    request = context.request_context.request
    headers: dict[str, str] = {}
    if isinstance(request, requests.Request):
        headers = {
            name.lower(): value for name, value in request.headers.items()
        }
    return gate.authenticate(headers)


def answer(
    context: mcpserver.Context,
    gate: identity.Authenticator,
    work: Callable[[values.Principal], object],
    journal: journals.Journal,
) -> dict[str, Any]:
    """Runs one tool as its caller and shapes the result.

    Args:
        context: The SDK's request context.
        gate: Names the caller.
        work: The tool's logic, given the caller.
        journal: Logs a drift line when a data call finds a source
            drifted from the bundle.

    Returns:
        The result as a JSON object.

    Raises:
        mcp.server.mcpserver.exceptions.ToolError: The caller is not
            authenticated, or the tool refused; the message is the
            reason, and hidden concepts read as not found. A drift's
            message says which concept may be stale, and one drift
            line is logged.
    """
    try:
        found = plain(work(caller(context, gate)), numbers=True)
    except errors.Drift as error:
        journal.drift(error)
        raise exceptions.ToolError(str(error)) from error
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
    app: mcpserver.MCPServer,
    toolbox: Toolbox,
    gate: identity.Authenticator,
    journal: journals.Journal,
) -> None:
    """Registers the eleven tools under one-word names.

    Args:
        app: The MCP app.
        toolbox: Gives the tool logic; asked on every call, so the
            tools it gives may be replaced while the app serves.
        gate: Names each tool's caller.
        journal: Logs the drift signal of a data call.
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
            gate,
            lambda principal: {
                "hits": toolbox().search(
                    principal, query, kinds, source, limit
                )
            },
            journal,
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
            gate,
            lambda principal: toolbox().concept(principal, path),
            journal,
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
            gate,
            lambda principal: {
                "related": toolbox().related(principal, path, depth)
            },
            journal,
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
            gate,
            lambda principal: toolbox().metric(
                principal, path, parameters or {}
            ),
            journal,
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
            gate,
            lambda principal: toolbox().query(principal, source, statement),
            journal,
        )

    def about(context: mcpserver.Context) -> dict[str, Any]:
        """Describes the bundle.

        Args:
            context: The request context.

        Returns:
            The summary.
        """
        return answer(context, gate, toolbox().about, journal)

    def gather(
        context: mcpserver.Context,
        question: str,
        budget: int = tools.BUDGET,
    ) -> dict[str, Any]:
        """Gathers the context a question needs, within a budget.

        Args:
            context: The request context.
            question: The question, in plain words.
            budget: The most tokens the excerpt may take.

        Returns:
            The excerpt.
        """
        return answer(
            context,
            gate,
            lambda principal: toolbox().context(principal, question, budget),
            journal,
        )

    def expand(context: mcpserver.Context, path: str) -> dict[str, Any]:
        """Follows a visible concept's links.

        Args:
            context: The request context.
            path: The concept ID.

        Returns:
            The excerpt.
        """
        return answer(
            context,
            gate,
            lambda principal: toolbox().expand(principal, path),
            journal,
        )

    def joins(context: mcpserver.Context, tables: list[str]) -> dict[str, Any]:
        """Connects visible tables by their shortest join path.

        Args:
            context: The request context.
            tables: The tables, the most wanted first.

        Returns:
            The excerpt.
        """
        return answer(
            context,
            gate,
            lambda principal: toolbox().joins(principal, tables),
            journal,
        )

    def check(
        context: mcpserver.Context, source: str, statement: str
    ) -> dict[str, Any]:
        """Compiles a query on a source, reading no row.

        Args:
            context: The request context.
            source: The source name.
            statement: The candidate query.

        Returns:
            The excerpt.
        """
        return answer(
            context,
            gate,
            lambda principal: toolbox().check(principal, source, statement),
            journal,
        )

    def find(context: mcpserver.Context, text: str) -> dict[str, Any]:
        """Finds the columns that hold the values a text names.

        Args:
            context: The request context.
            text: The question or phrase.

        Returns:
            The excerpt.
        """
        return answer(
            context,
            gate,
            lambda principal: toolbox().values(principal, text),
            journal,
        )

    functions: dict[str, Callable[..., dict[str, Any]]] = {
        "search": search,
        "concept": concept,
        "related": related,
        "metric": metric,
        "query": query,
        "about": about,
        "context": gather,
        "expand": expand,
        "values": find,
        "joins": joins,
        "check": check,
    }
    for name, description in DESCRIPTIONS:
        app.add_tool(functions[name], name=name, description=description)


async def bounded(request: requests.Request) -> bytes | None:
    """Reads a request's body, at most BODY bytes of it.

    Args:
        request: The HTTP request.

    Returns:
        The body, or None when it declares or sends more than BODY
        bytes; reading stops there.
    """
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > BODY:
        return None
    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > BODY:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def oversized() -> responses.Response:
    """Refuses a request whose body is larger than BODY.

    Returns:
        A 413 OAuth error reply, never cached.
    """
    return responses.JSONResponse(
        {"error": "invalid_request", "error_description": "body too large"},
        status_code=413,
        headers=STORE,
    )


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
            read = await bounded(request)
            if read is None:
                return oversized()
            fields.update(
                urllib.parse.parse_qsl(read.decode("utf-8", "replace"))
            )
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
        read = await bounded(request)
        if read is None:
            return oversized()
        try:
            fields = json.loads(read)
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


class Guard:
    """Refuses HTTP requests whose caller cannot be named.

    Without this server's OAuth the SDK checks no token, so the guard
    asks the authenticator about every HTTP request before the MCP
    app sees it. Each tool still names its caller again.

    Attributes:
        app: The ASGI application behind the guard.
        gate: Names each request's caller.
    """

    def __init__(
        self, app: asgi.ASGIApp, gate: identity.Authenticator
    ) -> None:
        """Wraps an application.

        Args:
            app: The ASGI application to guard.
            gate: Names each request's caller.
        """
        self.app = app
        self.gate = gate

    async def __call__(
        self, scope: asgi.Scope, receive: asgi.Receive, send: asgi.Send
    ) -> None:
        """Serves a request only when its caller can be named.

        Args:
            scope: The ASGI connection scope.
            receive: Reads the request's messages.
            send: Writes the response's messages.
        """
        if scope["type"] == "http":
            headers = {
                name.decode("latin-1").lower(): value.decode("latin-1")
                for name, value in scope.get("headers", ())
            }
            try:
                await anyio.to_thread.run_sync(self.gate.authenticate, headers)
            except errors.Denial as error:
                refused = responses.JSONResponse(
                    {"error": "unauthorized", "error_description": str(error)},
                    status_code=401,
                    headers=STORE,
                )
                await refused(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build(
    toolbox: tools.Tools | Toolbox,
    authority: oauth.Authority | None,
    transport: str = TRANSPORT,
    authenticator: identity.Authenticator | None = None,
    journal: journals.Journal | None = None,
) -> mcpserver.MCPServer:
    """Builds the MCP app.

    Args:
        toolbox: The tool logic, or a callable that gives it on every
            call, so a caller can replace the tools while the app
            serves, as the mutation self-test does.
        authority: Issues and validates this server's tokens; None
            when another authenticator names every caller.
        transport: Must be "streamable-http": only HTTP carries the
            headers every call is authorized by.
        authenticator: Names each caller; by default a Bearer over
            the authority. Only a Bearer authenticator gets the OAuth
            routes and the SDK's bearer check, from its authority.
        journal: Logs the drift signal of a data call; by default
            one JSON line on stdout, which Cloud Run ships to Cloud
            Logging.

    Returns:
        The app, with the eleven tools, the grounding resource and, for
        a Bearer authenticator, the OAuth routes.

    Raises:
        groundwork.core.errors.Invalid: The transport is not
            streamable HTTP, or no authenticator and no authority
            are given.
    """
    if transport != TRANSPORT:
        raise errors.Invalid(f"transport must be {TRANSPORT}")
    gate: identity.Authenticator
    if authenticator is not None:
        gate = authenticator
    elif authority is not None:
        gate = identity.Bearer(authority)
    else:
        raise errors.Invalid("a bearer needs an authority")
    options: dict[str, Any] = {}
    if isinstance(gate, identity.Bearer):
        options = {
            "token_verifier": verifier(gate.authority),
            "auth": settings.AuthSettings.model_validate(
                {
                    "issuer_url": gate.authority.config.url,
                    "resource_server_url": gate.authority.audience,
                    "validate_token_resource": False,
                }
            ),
        }
    app: mcpserver.MCPServer = mcpserver.MCPServer(
        NAME, instructions=grounding.RULE, **options
    )
    signals = journal or journals.Journal()
    if isinstance(toolbox, tools.Tools):
        fixed = toolbox
        register(app, lambda: fixed, gate, signals)
    else:
        register(app, toolbox, gate, signals)

    def rule() -> str:
        """Reads the grounding rule.

        Returns:
            The rule, as Markdown.
        """
        return grounding.RULE

    app.resource(RULE, name="grounding", mime_type="text/markdown")(rule)
    if isinstance(gate, identity.Bearer):
        mount(app, gate.authority)
    return app


def mount(app: mcpserver.MCPServer, authority: oauth.Authority) -> None:
    """Mounts the OAuth endpoints.

    Args:
        app: The MCP app.
        authority: Serves the endpoints.
    """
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


def web(
    app: mcpserver.MCPServer,
    authority: oauth.Authority | None,
    authenticator: identity.Authenticator | None = None,
    url: str | None = None,
) -> applications.Starlette:
    """Serves the app as stateless streamable HTTP.

    Only requests whose Host is the server's own host are served, to
    refuse DNS rebinding.

    Args:
        app: The app from build.
        authority: Names the server's public URL, unless url does;
            None when another authenticator names every caller.
        authenticator: The one given to build. Any but a Bearer puts
            a guard in front that refuses, with 401, every request it
            cannot name a caller for.
        url: The server's public URL; by default the authority's.

    Returns:
        The ASGI application, with the MCP endpoint at /mcp.

    Raises:
        groundwork.core.errors.Invalid: Neither a URL nor an
            authority names the server's public URL.
    """
    if url is None:
        if authority is None:
            raise errors.Invalid("the server needs its public URL")
        url = authority.config.url
    parts = urllib.parse.urlsplit(url)
    security = transport_security.TransportSecuritySettings(
        allowed_hosts=[parts.netloc],
        allowed_origins=[f"{parts.scheme}://{parts.netloc}"],
    )
    served = app.streamable_http_app(
        streamable_http_path=oauth.ENDPOINT,
        stateless_http=True,
        json_response=True,
        transport_security=security,
    )
    if authenticator is not None and not isinstance(
        authenticator, identity.Bearer
    ):
        served.add_middleware(Guard, gate=authenticator)
    return served

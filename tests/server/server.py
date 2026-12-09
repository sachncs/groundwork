# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the MCP app over streamable HTTP, behind its own OAuth."""

import datetime
import decimal
import json
import pathlib
import tempfile
import types
import urllib.parse
from collections.abc import Iterator
from typing import Any

import anyio
import pytest
from mcp.server.mcpserver import exceptions
from starlette import testclient

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.arms import agent
from groundwork.server import grounding
from groundwork.server import identity
from groundwork.server import journal
from groundwork.server import oauth
from groundwork.server import server
from groundwork.server import tokens
from tests.server import fakes

URL = "https://mcp.example.com"
ADA = fakes.ADA
VERSION = "2025-06-18"
TOOLS = [
    "search",
    "concept",
    "related",
    "metric",
    "query",
    "about",
    "context",
    "expand",
    "values",
    "joins",
    "check",
]


def authority(vault: Any = None) -> oauth.Authority:
    """Builds the authority the app trusts.

    Args:
        vault: Where refresh tokens are kept, if anywhere.

    Returns:
        The authority, whose Google exchange always grants ada.
    """
    return oauth.Authority(
        oauth.Config(url=URL, secret="s" * 32, client="google-client"),
        vault,
        lambda code, redirect: oauth.Grant(ADA.name, "refresh-9"),
        directory=lambda email: ADA.groups,
        spent=oauth.Spent(fakes.Ledger()),
    )


class Session:
    """An MCP client speaking JSON-RPC over the test transport.

    Attributes:
        client: The HTTP test client.
        token: The bearer token sent, if any.
        count: The last request id.
    """

    def __init__(self, client: testclient.TestClient, token: str) -> None:
        """Creates the session.

        Args:
            client: The HTTP test client.
            token: The bearer token to send.
        """
        self.client = client
        self.token = token
        self.count = 0

    def send(self, method: str, params: dict[str, Any]) -> Any:
        """Sends one request.

        Args:
            method: The JSON-RPC method.
            params: Its parameters.

        Returns:
            The HTTP response.
        """
        self.count += 1
        return self.client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "MCP-Protocol-Version": VERSION,
            },
            json={
                "jsonrpc": "2.0",
                "id": self.count,
                "method": method,
                "params": params,
            },
        )

    def call(self, name: str, **arguments: Any) -> dict[str, Any]:
        """Calls one tool.

        Args:
            name: The tool's name.
            **arguments: Its arguments.

        Returns:
            The tool result.
        """
        response = self.send(
            "tools/call", {"name": name, "arguments": arguments}
        )
        assert response.status_code == 200, response.text
        result: dict[str, Any] = response.json()["result"]
        return result


def body(result: dict[str, Any]) -> Any:
    """Reads a tool result's JSON text.

    Args:
        result: The tool result.

    Returns:
        The parsed JSON of its first text content.
    """
    return json.loads(result["content"][0]["text"])


@pytest.fixture(name="app")
def fixture() -> Iterator[tuple[testclient.TestClient, oauth.Authority, Any]]:
    """Serves the app over the test bundle and fakes.

    Yields:
        The HTTP client, the authority and the vault.
    """
    with tempfile.TemporaryDirectory() as folder:
        kit, _, _ = fakes.toolbox(pathlib.Path(folder))
        vault = fakes.vault()
        trusted = authority(vault)
        mcp = server.build(kit, trusted)
        with testclient.TestClient(
            server.web(mcp, trusted), base_url=URL
        ) as client:
            yield client, trusted, vault


def test_tools() -> None:
    """The app lists exactly the eleven one-word tools."""
    with tempfile.TemporaryDirectory() as folder:
        kit, _, _ = fakes.toolbox(pathlib.Path(folder))
        mcp = server.build(kit, authority())
        listed = anyio.run(mcp.list_tools)
        assert [tool.name for tool in listed] == TOOLS
        assert all(tool.description for tool in listed)
        resources = anyio.run(mcp.list_resources)
        assert [str(resource.uri) for resource in resources] == [server.RULE]
        with pytest.raises(errors.Invalid, match="streamable-http"):
            server.build(kit, authority(), "stdio")


def test_unauthenticated(app: Any) -> None:
    """Requests without this server's token are refused before work.

    Args:
        app: The served app, its authority and vault.
    """
    client, trusted, _ = app
    response = client.post("/mcp", json={})
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert "resource_metadata=" in challenge
    google = ".".join(
        (
            tokens.serialize({"alg": "RS256", "typ": "JWT"}),
            tokens.serialize({"iss": "https://accounts.google.com"}),
            tokens.encode(b"signature"),
        )
    )
    for token in (google, "ya29.opaque", "x"):
        session = Session(client, token)
        assert session.send("tools/list", {}).status_code == 401
    expired = oauth.Authority(trusted.config, None, None, lambda: 0.0).issue(
        ADA
    )
    assert Session(client, expired).send("tools/list", {}).status_code == 401


def test_session(app: Any) -> None:
    """An authenticated caller calls the tools as themselves.

    Args:
        app: The served app, its authority and vault.
    """
    client, trusted, _ = app
    session = Session(client, trusted.issue(ADA))
    listed = session.send("tools/list", {}).json()["result"]["tools"]
    assert [tool["name"] for tool in listed] == TOOLS
    hits = body(session.call("search", query="profit", limit=20))["hits"]
    paths = [hit["path"] for hit in hits]
    assert "glossary/pat" in paths
    assert "bigquery/acme/hr/salaries" not in paths
    assert {hit["tier"] for hit in hits} <= {
        tier.value for tier in values.Tier
    }
    hidden = session.call("concept", path="bigquery/acme/hr/salaries")
    assert hidden["isError"]
    assert "not found" in hidden["content"][0]["text"]
    page = body(session.call("concept", path="bigquery/acme/sales/orders"))
    assert page["tier"] == "human-reviewed"
    assert page["binding"]["name"] == fakes.ORDERS
    related = body(session.call("related", path="glossary/pat", depth=1))
    assert [link["path"] for link in related["related"]] == [
        "metrics/pat",
        "bigquery/acme/sales/orders",
    ]
    outcome = body(
        session.call(
            "metric",
            path="metrics/pat",
            parameters={"entities": ["acme"], "basis": "standalone"},
        )
    )
    assert outcome["attested"] is True
    assert outcome["rows"] == [[1234.5]]
    assert outcome["exact"] == [["1234.50"]]
    missing = session.call("metric", path="metrics/pat")
    assert missing["isError"]
    assert "missing parameters" in missing["content"][0]["text"]
    receipt = body(session.call("query", source="logs", statement="x"))
    assert receipt["rows"] == [["entry"]]
    summary = body(session.call("about"))
    assert summary["okf"] == "0.3" and summary["counts"]["concepts"] == 4
    rule = session.send("resources/read", {"uri": server.RULE}).json()
    assert rule["result"]["contents"][0]["text"] == grounding.RULE


def test_steps(app: Any) -> None:
    """Retrieval's step tools answer as the caller, with token counts.

    Args:
        app: The served app, its authority and vault.
    """
    client, trusted, _ = app
    session = Session(client, trusted.issue(ADA))
    gathered = body(session.call("context", question="profit after tax"))
    assert gathered["step"] == "context"
    count = gathered["tokens"]
    assert 0 < count <= 4000
    assert gathered["text"].endswith(f"[context: {count} tokens]")
    assert "(/metrics/pat.md)" in gathered["text"]
    assert 'CREATE TABLE "acme.sales.orders"' in gathered["text"]
    assert "acme.hr.salaries" not in gathered["text"]
    small = body(session.call("context", question="pay", budget=1))
    assert small["tokens"] <= 500
    reached = body(session.call("expand", path="glossary/pat"))
    assert reached["step"] == "expand" and reached["tokens"] > 0
    count = reached["tokens"]
    assert reached["text"].endswith(f"[expand: {count} tokens]")
    assert reached["text"].startswith("nothing found")
    hidden = session.call("expand", path="bigquery/acme/hr/salaries")
    assert hidden["isError"]
    assert "not found" in hidden["content"][0]["text"]
    path = body(session.call("joins", tables=[fakes.SALARIES]))
    assert "not found: acme.hr.salaries" in path["text"]
    listed = body(session.call("values", text="open orders"))
    assert listed["text"].startswith("nothing found")
    refused = session.call("check", source="logs", statement="SELECT 1")
    assert refused["isError"]
    assert "cannot compile" in refused["content"][0]["text"]


def test_routes(app: Any) -> None:
    """The OAuth endpoints are served over HTTP.

    Args:
        app: The served app, its authority and vault.
    """
    client, trusted, vault = app
    root = client.get(oauth.RESOURCE).json()
    assert root == trusted.resource()
    suffixed = client.get(oauth.RESOURCE + oauth.ENDPOINT).json()
    assert suffixed["resource"] == root["resource"]
    assert suffixed["authorization_servers"] == root["authorization_servers"]
    assert client.get(oauth.METADATA).json() == trusted.metadata()
    verifier = "v" * 50
    registered = client.post(
        oauth.REGISTER, json={"redirect_uris": ["http://127.0.0.1:9/cb"]}
    )
    assert registered.status_code == 201
    assert registered.headers["cache-control"] == "no-store"
    enrolled = registered.json()["client_id"]
    foreign = client.post(
        oauth.REGISTER, json={"redirect_uris": ["https://evil.example.com"]}
    )
    assert foreign.status_code == 400
    for junk in (b"not json", b"[1]"):
        malformed = client.post(oauth.REGISTER, content=junk)
        assert malformed.json()["error"] == "invalid_client_metadata"
    started = client.get(
        oauth.AUTHORIZE,
        params={
            "response_type": "code",
            "client_id": enrolled,
            "redirect_uri": "http://127.0.0.1:9/cb",
            "code_challenge": oauth.challenge(verifier),
            "code_challenge_method": "S256",
            "state": "s1",
        },
        follow_redirects=False,
    )
    assert started.status_code == 302
    google = urllib.parse.urlsplit(started.headers["location"])
    state = dict(urllib.parse.parse_qsl(google.query))["state"]
    back = client.get(
        oauth.CALLBACK,
        params={"code": "g", "state": state},
        follow_redirects=False,
    )
    assert back.status_code == 302
    assert vault.fetch(ADA) == "refresh-9"
    code = dict(
        urllib.parse.parse_qsl(
            urllib.parse.urlsplit(back.headers["location"]).query
        )
    )["code"]
    issued = client.post(
        oauth.TOKEN,
        content=urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "http://127.0.0.1:9/cb",
                "code_verifier": verifier,
            }
        ),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert issued.status_code == 200
    assert issued.headers["cache-control"] == "no-store"
    token = issued.json()["access_token"]
    assert trusted.validate(token) == ADA
    assert Session(client, token).send("tools/list", {}).status_code == 200
    refused = client.post(oauth.TOKEN, content="grant_type=password")
    assert refused.status_code == 400
    large = b"x" * (server.BODY + 1)
    for route in (oauth.TOKEN, oauth.REGISTER):
        oversized = client.post(route, content=large)
        assert oversized.status_code == 413
        assert oversized.json()["error"] == "invalid_request"

        def chunks(sent: bytes = large) -> Iterator[bytes]:
            """Streams a body without declaring its length.

            Args:
                sent: The body.

            Yields:
                Its two halves.
            """
            yield sent[: server.BODY]
            yield sent[server.BODY :]

        assert client.post(route, content=chunks()).status_code == 413


def test_caller() -> None:
    """A tool refuses a context without an HTTP bearer token."""
    trusted = authority()
    request = types.SimpleNamespace(request=None)
    context: Any = types.SimpleNamespace(request_context=request)
    with pytest.raises(exceptions.ToolError, match="bearer token"):
        server.answer(
            context,
            identity.Bearer(trusted),
            lambda principal: principal,
            journal.Journal(),
        )


def test_plain() -> None:
    """Results become JSON-ready values."""
    moment = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
    shaped = server.plain(
        {
            "tier": values.Tier.HUMAN,
            "at": moment,
            "day": moment.date(),
            "amount": decimal.Decimal("1.10"),
            "whole": decimal.Decimal("12.00"),
            "huge": decimal.Decimal("1e30"),
            "nan": decimal.Decimal("NaN"),
            "receipt": values.Receipt(source="w", statement="s"),
            "rows": ((1, None, True),),
            "other": b"x",
            1: frozenset(),
        }
    )
    assert shaped["tier"] == "human-reviewed"
    assert shaped["at"] == "2026-12-01T00:00:00+00:00"
    assert shaped["day"] == "2026-12-01"
    assert shaped["amount"] == "1.10" and shaped["whole"] == "12.00"
    assert "exact" not in shaped
    assert shaped["receipt"]["source"] == "w"
    assert shaped["rows"] == [[1, None, True]]
    assert shaped["other"] == "b'x'"
    assert shaped["1"] == "frozenset()"
    assert server.plain(values.Receipt) is not None


def test_figures() -> None:
    """MCP replies keep numbers as numbers, with exact decimal text."""
    receipt = values.Receipt(
        source="w",
        statement="s",
        rows=((decimal.Decimal("1.10"), 2, "x"), (None, 0.5, True)),
    )
    shaped = server.plain(
        {
            "amount": decimal.Decimal("1.10"),
            "whole": decimal.Decimal("12.00"),
            "huge": decimal.Decimal("1e30"),
            "nan": decimal.Decimal("NaN"),
            "receipt": receipt,
            "rows": [(1,)],
        },
        numbers=True,
    )
    assert shaped["amount"] == 1.1 and isinstance(shaped["amount"], float)
    assert shaped["whole"] == 12 and isinstance(shaped["whole"], int)
    assert shaped["huge"] == 1e30 and isinstance(shaped["huge"], float)
    assert shaped["nan"] == "NaN"
    assert "exact" not in shaped
    assert shaped["receipt"]["rows"] == [[1.1, 2, "x"], [None, 0.5, True]]
    assert shaped["receipt"]["exact"] == [["1.10", None, None], [None] * 3]
    clash = server.plain(
        {"rows": [(decimal.Decimal("1"),)], "exact": "mine"}, numbers=True
    )
    assert clash == {"rows": [[1]], "exact": "mine"}
    assert server.exact([1, 2]) is None
    text = json.loads(json.dumps(shaped))
    assert text["receipt"]["rows"][0][0] == 1.1


def test_numbers(app: Any) -> None:
    """A metric's numbers reach the client as JSON numbers.

    They cross the real MCP serialization over HTTP, and evaluation
    reads them back from the result as numbers a stated figure can
    match, while the exact decimal text travels beside them.

    Args:
        app: The served app, its authority and vault.
    """
    client, trusted, _ = app
    session = Session(client, trusted.issue(ADA))
    arguments = {
        "path": "metrics/pat",
        "parameters": {"entities": ["acme"], "basis": "standalone"},
    }
    result = session.call("metric", **arguments)
    for shaped in (body(result), result["structuredContent"]):
        cell = shaped["rows"][0][0]
        assert isinstance(cell, float) and cell == 1234.5
        assert shaped["exact"] == [["1234.50"]]
        assert shaped["receipts"][0]["rows"] == [[1234.5]]
        assert shaped["receipts"][0]["exact"] == [["1234.50"]]
        assert shaped["receipts"][1]["rows"] == [[True]]
        assert "exact" not in shaped["receipts"][1]
    call = agent.Call(name="metric", arguments=arguments, result=body(result))
    assert agent.receipt(call).numbers() == (1234.5,)
    stated = agent.Transcript("PAT was 1,234.5.", (call,))
    assert grounding.check(stated.text, agent.parse(stated).receipts).passed


def verify(token: str, audience: str) -> dict[str, object]:
    """Stands in for IAP's key check: "good" is ada's assertion.

    Args:
        token: The assertion.
        audience: The audience it must name.

    Returns:
        Ada's claims.

    Raises:
        groundwork.core.errors.Denial: The assertion is not "good".
    """
    if token != "good":
        raise errors.Denial("invalid IAP assertion")
    return {
        "iss": identity.ISSUER,
        "aud": audience,
        "exp": 2**40,
        "email": ADA.name,
    }


def test_proxy() -> None:
    """Behind IAP the assertion names the caller; no OAuth is served."""
    with tempfile.TemporaryDirectory() as folder:
        kit, _, _ = fakes.toolbox(pathlib.Path(folder))
        trusted = authority()
        groups = fakes.directory({ADA.name: ("hr",)})
        gate = identity.Proxy("/projects/1/x", groups, verify)
        mcp = server.build(kit, trusted, authenticator=gate)
        with testclient.TestClient(
            server.web(mcp, trusted, gate), base_url=URL
        ) as client:
            assert client.get(oauth.METADATA).status_code == 401
            for header in ({}, {identity.HEADER: "forged"}):
                refused = client.post("/mcp", json={}, headers=header)
                assert refused.status_code == 401
                assert refused.headers["cache-control"] == "no-store"
            session = Session(client, "ignored")
            client.headers[identity.HEADER] = "good"
            hits = body(session.call("search", query="profit", limit=20))
            assert "glossary/bonus" in [hit["path"] for hit in hits["hits"]]
            page = body(session.call("concept", path="metrics/pat"))
            assert page["path"] == "metrics/pat"
            assert client.get(oauth.METADATA).status_code == 404


def test_development() -> None:
    """Development callers are served only when explicitly enabled."""
    with tempfile.TemporaryDirectory() as folder:
        kit, _, _ = fakes.toolbox(pathlib.Path(folder))
        trusted = authority()
        for enabled in (False, True):
            gate = identity.Development(ADA, enabled)
            mcp = server.build(kit, trusted, authenticator=gate)
            with testclient.TestClient(
                server.web(mcp, trusted, gate), base_url=URL
            ) as client:
                session = Session(client, "ignored")
                if not enabled:
                    assert session.send("tools/list", {}).status_code == 401
                    continue
                summary = body(session.call("about"))
                assert summary["counts"]["concepts"] == 4


def test_drift() -> None:
    """A drifted data call answers stale and logs one anonymous line."""
    with tempfile.TemporaryDirectory() as folder:
        kit, _, _ = fakes.toolbox(pathlib.Path(folder))
        kit.sources["warehouse"] = fakes.Gone(
            "Not found: Table acme:sales.orders"
        )
        signals, kept = fakes.journal()
        trusted = authority()
        mcp = server.build(kit, trusted, journal=signals)
        with testclient.TestClient(
            server.web(mcp, trusted), base_url=URL
        ) as client:
            session = Session(client, trusted.issue(ADA))
            statement = "SELECT secret FROM acme.sales.orders"
            stale = session.call(
                "query", source="warehouse", statement=statement
            )
            missing = session.call("query", source="nowhere", statement="x")
    assert stale["isError"] and missing["isError"]
    text = stale["content"][0]["text"]
    assert "may be stale" in text and "bigquery/acme/sales/orders" in text
    assert len(kept.lines) == 1
    line = kept.lines[0]
    assert json.loads(line) == {
        "event": "drift",
        "source": "warehouse",
        "asset": fakes.ORDERS,
        "concept": "bigquery/acme/sales/orders",
        "at": fakes.NOW.isoformat(),
    }
    assert ADA.name not in line and "secret" not in line

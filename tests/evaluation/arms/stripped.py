# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the stripped arm and the bundle it serves."""

import datetime
import pathlib
import tempfile

from groundwork.bundle import bundle
from groundwork.core import values
from groundwork.evaluation.arms import agent
from groundwork.evaluation.arms import stripped
from tests.conformance import arms
from tests.evaluation.arms import PRINCIPAL
from tests.evaluation.arms import QUESTION
from tests.evaluation.arms import Scripted
from tests.evaluation.arms import token

BINDING = values.Binding(
    source="warehouse", kind="table", name="acme.sales.orders"
)
MOMENT = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
VERIFIED = (values.Event(by="human:ana", at=MOMENT),)
ORDERS = values.Concept(
    path="sales/orders",
    kind="BigQuery Table",
    title="Orders placed online",
    description="One row per order placed through the web shop.",
    body=(
        "# Orders\n\n"
        "Each order is placed by one customer; see"
        " [customers](/sales/customers.md) and [PAT](/glossary/pat.md).\n\n"
        "| Column | Type | Key | Description |\n"
        "|---|---|---|---|\n"
        "| `id` | INT64 | primary | The order number |\n"
        "| customer | INT64 |  | Who ordered |\n"
        "| amount | NUMERIC |\n\n"
        "| Example | Value |\n"
        "|---|---|\n"
        "| secret | 99 |\n"
    ),
    binding=BINDING,
    tags=("purchases", "sales"),
    links=("sales/customers", "glossary/pat", "sales/regions"),
    verified=VERIFIED,
    status=values.Status.STABLE,
    extensions={
        "x-groundwork-joins": [
            {"target": "sales/customers", "inferred": False, "on": "customer"},
            {"target": "sales/regions", "inferred": True},
        ],
        "x-groundwork-visibility": ["group:sales"],
    },
)
CUSTOMERS = values.Concept(
    path="sales/customers",
    kind="BigQuery Table",
    description="People who buy.",
    body="| Name | Kind |\n|---|---|\n| id | INT64 |",
)
LOG = values.Concept(
    path="logging/app/errors",
    kind="Log Stream",
    description="Errors.",
    body="Prose only.",
)
TERM = values.Concept(path="glossary/pat", kind="Reference", title="PAT")
METRIC = values.Concept(path="metrics/pat", kind="Attested Computation")
OLD = values.Concept(path="metrics/old", kind="Metric")


def test_conformance() -> None:
    """The stripped arm honours the Arm contract with a fake agent."""
    fake = Scripted(agent.Transcript("Not available from these sources."))
    subject = stripped.Stripped(agent.Agent(fake), "http://mcp/bare", token)
    arms.verify(subject, QUESTION, PRINCIPAL)
    assert subject.name == "stripped"
    assert fake.seen[0][2:] == ("http://mcp/bare", "token:ana@example.com")


def test_strip() -> None:
    """Strip removes exactly the meaning layer and keeps the rest."""
    concepts = [ORDERS, TERM, CUSTOMERS, METRIC, LOG, OLD]
    before = list(concepts)
    orders, customers, log = stripped.strip(concepts)
    assert concepts == before
    assert orders.path == ORDERS.path and orders.kind == ORDERS.kind
    assert orders.binding == BINDING and orders.verified == VERIFIED
    assert orders.title == "acme.sales.orders"
    assert orders.description == "" and orders.tags == ()
    assert orders.body == (
        "| Column | Type | Key |\n"
        "|---|---|---|\n"
        "| `id` | INT64 | primary |\n"
        "| customer | INT64 |  |\n"
        "| amount | NUMERIC |  |\n"
        "\n"
        "- [sales/customers](/sales/customers.md)\n"
    )
    assert orders.links == ("sales/customers",)
    assert orders.extensions == {
        "x-groundwork-joins": [
            {"target": "sales/customers", "inferred": False, "on": "customer"}
        ],
        "x-groundwork-visibility": ["group:sales"],
    }
    assert customers.title == "customers"
    assert (
        customers.body
        == "| Column | Type | Key |\n|---|---|---|\n| id | INT64 |  |\n"
    )
    assert log.body == "" and log.description == ""


def test_publish() -> None:
    """The stripped bundle publishes and reads back unchanged."""
    with tempfile.TemporaryDirectory() as folder:
        shelf = bundle.Bundle(pathlib.Path(folder))
        bare = stripped.strip([ORDERS, CUSTOMERS, TERM])
        shelf.publish(bare)
        loaded = {concept.path: concept for concept in shelf.load()}
    assert set(loaded) == {"sales/orders", "sales/customers"}
    orders = loaded["sales/orders"]
    assert orders.links == ("sales/customers",)
    assert orders.binding is not None
    assert orders.binding.name == "acme.sales.orders"
    assert orders.description == "" and orders.tags == ()

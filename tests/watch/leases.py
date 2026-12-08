# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: renewing leases without churn or trust loss."""

import dataclasses
import datetime

from groundwork.bundle import trust
from groundwork.core import values
from groundwork.watch import leases
from tests.watch import fakes

DAY = datetime.timedelta(days=1)


def reviewed(lease: datetime.datetime | None) -> values.Concept:
    """Builds a human-reviewed concept with a lease.

    Args:
        lease: The concept's lease, if any.

    Returns:
        The concept.
    """
    asset = fakes.table("acme.sales.orders", ("id", "INT64"))
    return dataclasses.replace(
        fakes.bound("sales/orders", asset, human=True), lease=lease
    )


def test_renew() -> None:
    """A lease near its end moves; generated and verified do not."""
    concept = reviewed(fakes.NOW + DAY)
    renewed = leases.renew(concept, fakes.NOW)
    assert renewed.lease == fakes.NOW + leases.LEASE
    assert renewed.generated == concept.generated
    assert renewed.verified == concept.verified
    assert trust.tier(renewed) is values.Tier.HUMAN
    assert dataclasses.replace(renewed, lease=concept.lease) == concept


def test_margin() -> None:
    """A lease with the margin or more left is not rewritten."""
    concept = reviewed(fakes.NOW + 2 * DAY)
    assert leases.renew(concept, fakes.NOW) is concept
    assert not leases.due(concept, fakes.NOW)
    later = reviewed(fakes.NOW + 5 * DAY)
    assert leases.renew(later, fakes.NOW) is later
    custom = leases.renew(later, fakes.NOW, 10 * DAY, 6 * DAY)
    assert custom.lease == fakes.NOW + 10 * DAY


def test_missing() -> None:
    """A concept without a lease, or a lapsed one, gets one."""
    assert leases.due(reviewed(None), fakes.NOW)
    assert leases.renew(reviewed(None), fakes.NOW).lease == (
        fakes.NOW + leases.LEASE
    )
    lapsed = reviewed(fakes.NOW - 3 * DAY)
    assert leases.renew(lapsed, fakes.NOW).lease == fakes.NOW + leases.LEASE

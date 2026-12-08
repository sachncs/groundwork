# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Leases: keeping concepts fresh without churning the bundle.

A concept's stale_after is a lease. Each sync that confirms a concept
sets it to the sync time plus the lease, but only once less than a
margin remains, so most syncs rewrite nothing. A renewal is a trivial
edit: it never moves generated or touches verified, so trust tiers
survive it. If syncing stops, leases run out and concepts report
stale, which makes the failure visible.

Typical use:

    >>> import datetime
    >>> from groundwork.core import values
    >>> from groundwork.watch import leases
    >>> synced = datetime.datetime(2026, 12, 1,
    ...                            tzinfo=datetime.timezone.utc)
    >>> concept = values.Concept(path="glossary/pat", kind="Reference")
    >>> leases.renew(concept, synced).lease.isoformat()
    '2026-12-08T00:00:00+00:00'
"""

import dataclasses
import datetime

from groundwork.core import values

LEASE = datetime.timedelta(days=7)
MARGIN = datetime.timedelta(days=2)


def due(
    concept: values.Concept,
    synced: datetime.datetime,
    margin: datetime.timedelta = MARGIN,
) -> bool:
    """Reports whether a concept's lease should be renewed.

    Args:
        concept: The concept.
        synced: When the sync that confirms it ran, timezone-aware.
        margin: Renew once less than this much of the lease remains.

    Returns:
        True when the concept has no lease or less than the margin
        of it remains.
    """
    return concept.lease is None or concept.lease - synced < margin


def renew(
    concept: values.Concept,
    synced: datetime.datetime,
    lease: datetime.timedelta = LEASE,
    margin: datetime.timedelta = MARGIN,
) -> values.Concept:
    """Extends a concept's lease when it is close to running out.

    Args:
        concept: The concept a sync just confirmed.
        synced: When the sync ran, timezone-aware.
        lease: How long a confirmation keeps the concept fresh.
        margin: Renew only once less than this much remains.

    Returns:
        The concept with its lease set to synced plus lease when it
        was due, or the very same concept otherwise. Nothing else
        changes: generated and verified are left alone.
    """
    if not due(concept, synced, margin):
        return concept
    return dataclasses.replace(concept, lease=synced + lease)

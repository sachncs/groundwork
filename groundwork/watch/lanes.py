# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Lanes: deciding which changes apply at once and which need review.

The fact lane writes deterministic facts on concepts no person has
reviewed: a schema table gains added or retyped columns, a removed
asset's concept is deprecated, and a broken claim makes its concept
stale at once. Everything else goes to the review lane as a proposal:
anything touching a human-reviewed concept, deletions, renames,
joins, metrics, re-drafted text, redefined columns and broken
claims. A broken claim is in both lanes: the fact lane marks the
concept stale, and a reviewer is asked to fix or drop the claim.

Only an edit that rewrites the body moves generated. A deprecation,
a stale mark or a recorded fingerprint is trivial and never does, so
trust tiers survive it.

Typical use:

    >>> import datetime
    >>> from groundwork.core import values
    >>> from groundwork.watch import changes, lanes
    >>> concept = values.Concept(path="sales/orders",
    ...                          kind="BigQuery Table")
    >>> change = changes.Change(kind=changes.Kind.REMOVED,
    ...     source="warehouse", asset="acme.orders",
    ...     concept="sales/orders")
    >>> lanes.route(change, concept)
    'fact'
    >>> now = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
    >>> lanes.apply(change, concept, now).status
    <Status.DEPRECATED: 'deprecated'>
"""

import dataclasses
import datetime
from collections.abc import Sequence

from groundwork.bundle import trust
from groundwork.core import values
from groundwork.watch import changes
from groundwork.watch import impact
from groundwork.watch import schema

FACT = "fact"
REVIEW = "review"
PRODUCER = "groundwork/watch"
METRIC = "Attested Computation"
REVIEWED = frozenset(
    (
        changes.Kind.ADDED,
        changes.Kind.RENAMED,
        changes.Kind.MEANING,
        changes.Kind.REDEFINED,
    )
)


def metric(concept: values.Concept) -> bool:
    """Reports whether a concept is a metric.

    Args:
        concept: The concept.

    Returns:
        True for an attested computation, or any concept that names
        a computation or an attester.
    """
    return concept.kind == METRIC or any(
        key in concept.extensions for key in impact.STATEMENTS
    )


def joins(concept: values.Concept) -> bool:
    """Reports whether a concept declares any joins.

    Args:
        concept: The concept.

    Returns:
        True when its x-groundwork-joins lists at least one join.
    """
    listed = concept.extensions.get(impact.JOINS)
    return isinstance(listed, (list, tuple)) and bool(listed)


def safe(change: changes.Change, concept: values.Concept) -> bool:
    """Reports whether a structure change only adds or retypes columns.

    A dropped column may break a link, join, metric or question, so
    it needs review. A retyped column on a concept with joins may
    break a join, so it needs review too.

    Args:
        change: A structure or recreation change.
        concept: The concept bound to the asset.

    Returns:
        True when the schema table can be rewritten as a fact.
    """
    if change.surveyed is None:
        return False
    listed = schema.columns(concept.body) or {}
    now = {column.name: column.kind for column in change.surveyed.columns}
    if any(name not in now for name in listed):
        return False
    retyped = any(listed[name] != now[name] for name in listed)
    return not (retyped and joins(concept))


def same(change: changes.Change, concept: values.Concept) -> bool:
    """Reports whether a recreated asset kept its structure and meaning.

    Args:
        change: A recreation.
        concept: The concept bound to the asset.

    Returns:
        True when the recorded and new structure and meaning hashes
        are equal, so only the identity needs recording.
    """
    recorded = concept.binding.fingerprint if concept.binding else None
    mark = change.fingerprint
    return (
        recorded is not None
        and mark is not None
        and recorded.structure == mark.structure
        and recorded.meaning == mark.meaning
    )


def route(change: changes.Change, concept: values.Concept | None) -> str:
    """Chooses the lane for a change.

    Args:
        change: The change.
        concept: The concept bound to the asset, or None when no
            concept is.

    Returns:
        FACT when the change is a deterministic fact on a concept no
        person has reviewed, and REVIEW otherwise.
    """
    if concept is None or change.kind in REVIEWED:
        return REVIEW
    if trust.tier(concept) is values.Tier.HUMAN or metric(concept):
        return REVIEW
    if change.kind is changes.Kind.STRUCTURE:
        return FACT if safe(change, concept) else REVIEW
    if change.kind is changes.Kind.RECREATED:
        return FACT if same(change, concept) else REVIEW
    return FACT


def rebind(change: changes.Change, concept: values.Concept) -> values.Concept:
    """Records an asset's new fingerprint and schema as facts.

    Args:
        change: A structure or recreation change.
        concept: The concept bound to the asset.

    Returns:
        The concept with its binding's identity and structure hashes
        updated and, for a structure change, its schema table
        rewritten. The recorded meaning hash is kept, so a meaning
        change still waits for review.
    """
    binding = concept.binding
    mark = change.fingerprint
    if binding is not None and mark is not None:
        recorded = binding.fingerprint
        meaning = recorded.meaning if recorded else mark.meaning
        binding = dataclasses.replace(
            binding,
            fingerprint=dataclasses.replace(mark, meaning=meaning),
        )
    body = concept.body
    if change.surveyed is not None and change.kind is changes.Kind.STRUCTURE:
        body = schema.update(body, change.surveyed.columns)
    return dataclasses.replace(concept, binding=binding, body=body)


def apply(
    change: changes.Change,
    concept: values.Concept | None,
    now: datetime.datetime,
) -> values.Concept | str:
    """Applies a fact-lane change, or writes a review-lane proposal.

    Args:
        change: The change.
        concept: The concept bound to the asset, if any.
        now: The moment of the sync, timezone-aware.

    Returns:
        For the fact lane, the updated concept: a removed asset's
        concept is deprecated, a broken claim sets the lease to now,
        and a structure change rewrites the schema table. For the
        review lane, the proposal text.
    """
    if concept is None or route(change, concept) == REVIEW:
        return propose(change, concept)
    if change.kind is changes.Kind.REMOVED:
        return dataclasses.replace(concept, status=values.Status.DEPRECATED)
    if change.kind is changes.Kind.BROKEN:
        return dataclasses.replace(concept, lease=now)
    updated = rebind(change, concept)
    if updated.body != concept.body:
        moved = values.Event(by=PRODUCER, at=now)
        updated = dataclasses.replace(updated, generated=moved)
    return updated


def propose(
    change: changes.Change,
    concept: values.Concept | None,
    dependents: Sequence[str] = (),
) -> str:
    """Writes the proposal a reviewer reads for a change.

    Args:
        change: The change.
        concept: The concept bound to the asset, if any.
        dependents: The concept paths and questions it affects.

    Returns:
        One paragraph naming the change, the asset, the concept and
        every dependent. A rename is only ever proposed.
    """
    subject = concept.path if concept is not None else "no concept"
    detail = change.detail or "changed"
    text = (
        f"{change.kind.value}: {change.source}/{change.asset}"
        f" ({subject}): {detail}."
    )
    if change.kind is changes.Kind.RENAMED:
        text += f" Proposed rename to {change.target}; not applied."
    if change.kind is changes.Kind.ADDED:
        text += " Draft a concept for it."
    if change.claims:
        broken = ", ".join(
            f"{claim.kind} on {claim.column}" for claim in change.claims
        )
        text += f" Fix or drop the claims: {broken}."
    if change.columns:
        named = ", ".join(change.columns)
        text += f" Check what the values of {named} now mean."
    if dependents:
        text += " Affects " + ", ".join(dependents) + "."
    return text

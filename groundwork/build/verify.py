# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Verify: recording that a person reviewed some concepts.

verify adds a human:<reviewer> event to each named concept, which
makes it human-reviewed for as long as its content stays the same.
The human scheme is only for content a person confirmed, so the
reviewer must look like a person's identifier rather than a service
account or a bot, and one call may verify only a few concepts, so
bulk rubber-stamping stays visible. Every concept is read before any
is written, so a bad path leaves the bundle unchanged.

Typical use:

    >>> import datetime
    >>> import pathlib
    >>> import tempfile
    >>> from groundwork.build import verify
    >>> from groundwork.bundle import bundle
    >>> from groundwork.bundle import trust
    >>> from groundwork.core import values
    >>> day = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     shelf = bundle.Bundle(pathlib.Path(folder))
    ...     shelf.publish([values.Concept(path="glossary/pat",
    ...                                   kind="Reference")])
    ...     done = verify.verify(shelf, ["glossary/pat"], "ana", day)
    ...     trust.tier(shelf.read("glossary/pat"))
    <Tier.HUMAN: 'human-reviewed'>
"""

import dataclasses
import datetime
import re
from collections.abc import Sequence

from groundwork.bundle import bundle
from groundwork.core import errors
from groundwork.core import values

LIMIT = 20
PERSON = re.compile(
    r"^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?(?:@[a-z0-9-]+(?:\.[a-z0-9-]+)+)?$",
    re.IGNORECASE,
)
MACHINES = frozenset(
    {"bot", "robot", "ci", "automation", "service", "noreply", "build"}
)
DOMAINS = ("gserviceaccount.com",)


def person(reviewer: str) -> bool:
    """Reports whether a reviewer looks like a person's identifier.

    Args:
        reviewer: A user name or email address, without a scheme.

    Returns:
        True for a plain user name or email; False for anything with
        a scheme, spaces or other marks, for service accounts, and
        for names that announce a bot or an automation.
    """
    if not PERSON.match(reviewer):
        return False
    local, _, domain = reviewer.lower().partition("@")
    if domain.endswith(DOMAINS):
        return False
    words = set(re.split(r"[._-]+", local))
    return not words & MACHINES and not local.endswith("bot")


def verify(  # pylint: disable=redefined-outer-name
    bundle: bundle.Bundle,
    paths: Sequence[str],
    reviewer: str,
    now: datetime.datetime,
    limit: int = LIMIT,
) -> tuple[values.Concept, ...]:
    """Records a person's review of each named concept.

    Each concept gains a {by: human:<reviewer>, at: now} event, and a
    draft becomes stable. The files are rewritten and the review is
    entered in log.md.

    Args:
        bundle: The bundle.
        paths: The concept IDs reviewed.
        reviewer: The person's user name or email, without a scheme.
        now: When the review happened, timezone-aware.
        limit: The most concepts one call may verify.

    Returns:
        The verified concepts, in the order named.

    Raises:
        groundwork.core.errors.Invalid: More than limit paths were
            named, the reviewer does not look like a person, now has
            no timezone or precedes a concept's generation, or a
            path names no concept.
    """
    if len(paths) > limit:
        raise errors.Invalid(
            f"{len(paths)} concepts at once; the limit is {limit}"
        )
    if not person(reviewer):
        raise errors.Invalid(f"{reviewer!r} is not a person's identifier")
    if now.tzinfo is None:
        raise errors.Invalid("the review time needs a timezone")
    unique = list(dict.fromkeys(paths))
    concepts = [bundle.read(path) for path in unique]
    for concept in concepts:
        if concept.generated is not None and now < concept.generated.at:
            raise errors.Invalid(
                f"{concept.path} was generated after the review time"
            )
    event = values.Event(by=f"human:{reviewer}", at=now)
    verified = tuple(
        dataclasses.replace(
            concept,
            verified=(*concept.verified, event),
            status=(
                values.Status.STABLE
                if concept.status is values.Status.DRAFT
                else concept.status
            ),
        )
        for concept in concepts
    )
    for concept in verified:
        bundle.write(concept)
    if verified:
        names = ", ".join(unique)
        bundle.record(f"Verified {names} as human:{reviewer}.", now.date())
    return verified

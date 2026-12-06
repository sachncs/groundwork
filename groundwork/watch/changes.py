# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Changes: what a reconcile found different between source and bundle.

A watcher compares what a source holds now with what the bundle says
it held, and names each difference as one Change of one Kind. Later
scenes find who depends on the change and route it to a lane.

Typical use:

    >>> from groundwork.watch import changes
    >>> change = changes.Change(
    ...     kind=changes.Kind.REMOVED,
    ...     source="warehouse",
    ...     asset="acme.sales.orders",
    ...     concept="bigquery/acme/sales/orders",
    ... )
    >>> change.kind.value
    'removed'
"""

import dataclasses
import enum

from groundwork.core import values


class Kind(enum.Enum):
    """The ways an asset can differ from what the bundle recorded.

    Attributes:
        ADDED: The source holds an asset no concept is bound to.
        REMOVED: A bound asset is no longer in the source.
        RECREATED: The name is the same but the identity is new, as
            after a drop and recreate.
        STRUCTURE: Columns, types, keys or partitioning changed.
        MEANING: The source's descriptions, labels or tags changed.
        RENAMED: A drop and an add in one run share a structure. It
            is only ever proposed, never applied.
        BROKEN: A data fact the bundle asserts no longer holds.
        REDEFINED: A column kept its name but its values moved, as
            when codes are reassigned or units change.
    """

    ADDED = "added"
    REMOVED = "removed"
    RECREATED = "recreated"
    STRUCTURE = "structure"
    MEANING = "meaning"
    RENAMED = "renamed"
    BROKEN = "broken"
    REDEFINED = "redefined"


@dataclasses.dataclass(frozen=True, slots=True)
class Change:
    """One difference between a source and the bundle.

    Attributes:
        kind: What kind of difference it is.
        source: The configured name of the source.
        asset: The asset's fully qualified name. For a rename, the
            name the bundle recorded.
        concept: The path of the concept bound to the asset, or None
            when no concept is bound, as for an added asset.
        detail: A short explanation for people.
        surveyed: The asset as the source holds it now, or None when
            it is gone.
        fingerprint: The asset's fingerprint now, or None when gone.
        target: For a rename, the asset's proposed new name.
        claims: For a broken change, the claims that no longer hold.
        columns: For a redefinition, the columns whose values moved.
    """

    kind: Kind
    source: str
    asset: str
    concept: str | None
    detail: str = ""
    surveyed: values.Asset | None = None
    fingerprint: values.Fingerprint | None = None
    target: str | None = None
    claims: tuple[values.Claim, ...] = ()
    columns: tuple[str, ...] = ()

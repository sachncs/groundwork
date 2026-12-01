# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Classify: naming each difference between a survey and the bundle.

The bundle records each bound asset's fingerprint in its concept's
binding. Comparing those records with a fresh survey, its fingerprints
and the profiles of the claims that were due reveals every change:
an identity gone is a removal, an unknown name an addition, a new
identity under an old name a recreation, and a changed hash a change
of structure or meaning. A removal and an addition that share a
structure are proposed as a rename instead.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.watch import classify
    >>> asset = values.Asset(source="warehouse", name="acme.orders",
    ...                      kind="table")
    >>> mark = values.Fingerprint("a", "b", "c")
    >>> [change.kind.value
    ...  for change in classify.compare([], [asset], {"acme.orders": mark},
    ...                                 {})]
    ['added']
"""

import dataclasses
from collections.abc import Mapping, Sequence

from groundwork.core import values
from groundwork.watch import changes


def compare(
    concepts: Sequence[values.Concept],
    assets: Sequence[values.Asset],
    fingerprints: Mapping[str, values.Fingerprint],
    profiles: Mapping[str, values.Profile],
) -> tuple[changes.Change, ...]:
    """Classifies every difference between one source and the bundle.

    Args:
        concepts: The concepts bound to the source's assets.
        assets: The assets the source holds now, from survey.
        fingerprints: Each surveyed asset's fingerprint, by name.
        profiles: The profile of each asset whose claims were due,
            by name.

    Returns:
        The changes, ordered by asset name and then by kind. Concepts
        already deprecated are never reported removed again, and a
        concept with no recorded fingerprint is only checked for
        broken claims.
    """
    bound = {
        concept.binding.name: concept
        for concept in concepts
        if concept.binding is not None
    }
    present = {asset.name: asset for asset in assets}
    gone = [
        concept
        for name, concept in bound.items()
        if name not in present
        and concept.status is not values.Status.DEPRECATED
    ]
    new = [asset for asset in assets if asset.name not in bound]
    found = renames(gone, new, fingerprints)
    renamed = {change.asset for change in found}
    moved = {change.target for change in found}
    for concept in gone:
        if concept.binding is not None and concept.binding.name not in renamed:
            found.append(removal(concept, concept.binding))
    for asset in new:
        if asset.name not in moved:
            found.append(addition(asset, fingerprints.get(asset.name)))
    for name, concept in bound.items():
        if name in present:
            found.extend(
                differences(
                    concept,
                    present[name],
                    fingerprints.get(name),
                    profiles.get(name),
                )
            )
    order = list(changes.Kind)
    return tuple(
        sorted(
            found, key=lambda change: (change.asset, order.index(change.kind))
        )
    )


def renames(
    gone: Sequence[values.Concept],
    new: Sequence[values.Asset],
    fingerprints: Mapping[str, values.Fingerprint],
) -> list[changes.Change]:
    """Pairs each removal with an addition of the same structure.

    Args:
        gone: The concepts whose assets are no longer surveyed.
        new: The surveyed assets no concept is bound to.
        fingerprints: Each surveyed asset's fingerprint, by name.

    Returns:
        One proposed rename per pair, each addition used at most
        once. Removals without a recorded fingerprint never pair.
    """
    found: list[changes.Change] = []
    used: set[str] = set()
    for concept in gone:
        if concept.binding is None or concept.binding.fingerprint is None:
            continue
        recorded = concept.binding.fingerprint
        for asset in new:
            mark = fingerprints.get(asset.name)
            if asset.name in used or mark is None:
                continue
            if mark.structure != recorded.structure:
                continue
            used.add(asset.name)
            found.append(
                changes.Change(
                    kind=changes.Kind.RENAMED,
                    source=concept.binding.source,
                    asset=concept.binding.name,
                    concept=concept.path,
                    detail=f"may now be {asset.name}",
                    surveyed=asset,
                    fingerprint=mark,
                    target=asset.name,
                )
            )
            break
    return found


def removal(
    concept: values.Concept, binding: values.Binding
) -> changes.Change:
    """Reports that a concept's asset is gone.

    Args:
        concept: The concept whose asset was not surveyed.
        binding: The concept's binding.

    Returns:
        The removal.
    """
    return changes.Change(
        kind=changes.Kind.REMOVED,
        source=binding.source,
        asset=binding.name,
        concept=concept.path,
        detail="no longer in the source",
    )


def addition(
    asset: values.Asset, fingerprint: values.Fingerprint | None
) -> changes.Change:
    """Reports an asset no concept is bound to.

    Args:
        asset: The new asset.
        fingerprint: Its fingerprint, if computed.

    Returns:
        The addition.
    """
    return changes.Change(
        kind=changes.Kind.ADDED,
        source=asset.source,
        asset=asset.name,
        concept=None,
        detail=f"new {asset.kind}",
        surveyed=asset,
        fingerprint=fingerprint,
    )


def differences(
    concept: values.Concept,
    asset: values.Asset,
    fingerprint: values.Fingerprint | None,
    profile: values.Profile | None,
) -> list[changes.Change]:
    """Compares one bound concept with the asset it describes.

    Args:
        concept: The concept, bound to the asset.
        asset: The asset as surveyed now.
        fingerprint: The asset's fingerprint now, if computed.
        profile: The profile of its due claims, if any were due.

    Returns:
        A recreation alone when the identity changed; otherwise any
        structure and meaning changes; then a broken change when the
        profile lists claims that no longer hold.
    """
    found: list[changes.Change] = []
    recorded = concept.binding.fingerprint if concept.binding else None

    def change(kind: changes.Kind, detail: str) -> changes.Change:
        """Builds a change of the concept's asset.

        Args:
            kind: The kind of change.
            detail: A short explanation for people.

        Returns:
            The change, carrying the asset and its fingerprint.
        """
        return changes.Change(
            kind=kind,
            source=asset.source,
            asset=asset.name,
            concept=concept.path,
            detail=detail,
            surveyed=asset,
            fingerprint=fingerprint,
        )

    if recorded is not None and fingerprint is not None:
        if recorded.identity != fingerprint.identity:
            found.append(
                change(changes.Kind.RECREATED, "dropped and recreated")
            )
        else:
            if recorded.structure != fingerprint.structure:
                found.append(
                    change(changes.Kind.STRUCTURE, "structure changed")
                )
            if recorded.meaning != fingerprint.meaning:
                found.append(change(changes.Kind.MEANING, "meaning changed"))
    if profile is not None and profile.broken:
        columns = ", ".join(claim.column for claim in profile.broken)
        broken = change(changes.Kind.BROKEN, f"claims broken on {columns}")
        found.append(dataclasses.replace(broken, claims=profile.broken))
    return found

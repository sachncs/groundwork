# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Classify: naming each difference between a survey and the bundle.

The bundle records each bound asset's fingerprint in its concept's
binding. Comparing those records with a fresh survey, its fingerprints
and the profiles of the claims that were due reveals every change:
an identity gone is a removal, an unknown name an addition, a new
identity under an old name a recreation, and a changed hash a change
of structure or meaning. A removal and an addition that share a
structure are proposed as a rename instead.

A column can also keep its name and type while its values change
meaning. When the concept records sketches of its columns' values,
each is compared with a fresh sketch: with the row count unchanged,
any change to the values means they were rewritten in place; once
rows were added or removed, only a move a table's growth would not
make counts, such as a code vanishing, a code's or the nulls' share
of rows moving by more than a tenth, or numbers' range changing
tenfold. Either way the column is redefined, and when both sketches
record its codes, the redefinition tells which codes kept their rows
and which moved, so impact can pass over a statement that compares
the column only with kept values.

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

from groundwork.bundle import sketches
from groundwork.core import values
from groundwork.watch import changes

TOLERANCE = 0.1
SCALE = 10.0


def compare(
    concepts: Sequence[values.Concept],
    assets: Sequence[values.Asset],
    fingerprints: Mapping[str, values.Fingerprint],
    profiles: Mapping[str, values.Profile],
    sketched: Mapping[str, Sequence[values.Sketch]] | None = None,
) -> tuple[changes.Change, ...]:
    """Classifies every difference between one source and the bundle.

    Args:
        concepts: The concepts bound to the source's assets.
        assets: The assets the source holds now, from survey.
        fingerprints: Each surveyed asset's fingerprint, by name.
        profiles: The profile of each asset whose claims were due,
            by name.
        sketched: The fresh sketches of each asset whose concept
            records sketches and was due, by name; none by default.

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
                    (sketched or {}).get(name, ()),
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
    fresh: Sequence[values.Sketch] = (),
) -> list[changes.Change]:
    """Compares one bound concept with the asset it describes.

    Args:
        concept: The concept, bound to the asset.
        asset: The asset as surveyed now.
        fingerprint: The asset's fingerprint now, if computed.
        profile: The profile of its due claims, if any were due.
        fresh: The asset's columns sketched now, if it was due.

    Returns:
        A recreation alone when the identity changed; otherwise any
        structure and meaning changes, then a redefinition when a
        column it sketched before moved; then a broken change when
        the profile lists claims that no longer hold.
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
    recreated = any(entry.kind is changes.Kind.RECREATED for entry in found)
    sketched = sketches.recorded(concept)
    moves = redefinitions(sketched, fresh)
    if moves and not recreated:
        said = ", ".join(f"{column} {why}" for column, why in moves)
        redefined = change(changes.Kind.REDEFINED, f"values moved: {said}")
        named = tuple(column for column, _ in moves)
        now = {sketch.column: sketch for sketch in fresh}
        codes = (recoding(sketched[column], now[column]) for column in named)
        found.append(
            dataclasses.replace(
                redefined,
                columns=named,
                codes=tuple(entry for entry in codes if entry is not None),
            )
        )
    if profile is not None and profile.broken:
        columns = ", ".join(claim.column for claim in profile.broken)
        broken = change(changes.Kind.BROKEN, f"claims broken on {columns}")
        found.append(dataclasses.replace(broken, claims=profile.broken))
    return found


def share(part: int, whole: int) -> float:
    """Divides a count by the rows it is part of.

    Args:
        part: The count.
        whole: The rows.

    Returns:
        The share, or zero when there are no rows.
    """
    return part / whole if whole else 0.0


def recoded(recorded: values.Sketch, now: values.Sketch) -> bool:
    """Reports whether a coded column's codes moved.

    Args:
        recorded: The column's sketch the concept records, with codes.
        now: Its fresh sketch.

    Returns:
        True when a recorded code is gone, the column is no longer
        coded, or a code's share of rows moved by more than the
        tolerance.
    """
    after = dict(now.codes)
    for code, count in recorded.codes:
        if code not in after:
            return True
        gap = share(after[code], now.rows) - share(count, recorded.rows)
        if abs(gap) > TOLERANCE:
            return True
    return False


def rescaled(recorded: values.Sketch, now: values.Sketch) -> bool:
    """Reports whether a numeric column's range changed scale.

    Args:
        recorded: The column's sketch the concept records.
        now: Its fresh sketch.

    Returns:
        True when both hold numbers and the width of their range grew
        or shrank by the scale factor or more, as a change of units
        would make it.
    """
    if None in (recorded.low, recorded.high, now.low, now.high):
        return False
    before = float(recorded.high or 0) - float(recorded.low or 0)
    after = float(now.high or 0) - float(now.low or 0)
    if before <= 0 or after <= 0:
        return False
    return after >= before * SCALE or before >= after * SCALE


def weigh(recorded: values.Sketch, now: values.Sketch) -> str:
    """Weighs whether one column's values moved enough to be redefined.

    Args:
        recorded: The column's sketch the concept records.
        now: Its fresh sketch.

    Returns:
        Why the column is redefined, for people, or an empty string
        when its values did not move materially.
    """
    if now.rows == recorded.rows:
        return "" if now.digest == recorded.digest else "rewritten in place"
    nulls = share(now.nulls, now.rows) - share(recorded.nulls, recorded.rows)
    if abs(nulls) > TOLERANCE:
        return "nulls moved"
    if recorded.codes and recoded(recorded, now):
        return "codes moved"
    if rescaled(recorded, now):
        return "scale changed"
    return ""


def held(
    count: int, recount: int, recorded: values.Sketch, now: values.Sketch
) -> bool:
    """Reports whether a count of rows stayed, as tables go.

    Args:
        count: The rows the recorded sketch counted.
        recount: The rows the fresh sketch counts.
        recorded: The column's sketch the concept records.
        now: Its fresh sketch.

    Returns:
        True when the counts are equal over unchanged rows, or their
        shares of rows differ by no more than the tolerance once
        rows were added or removed.
    """
    if now.rows == recorded.rows:
        return recount == count
    gap = share(recount, now.rows) - share(count, recorded.rows)
    return abs(gap) <= TOLERANCE


def recoding(
    recorded: values.Sketch, now: values.Sketch
) -> changes.Recoding | None:
    """Tells which codes of a redefined column moved.

    A code keeps its rows when both sketches hold it with the same
    count, or, once rows were added or removed, with a share of rows
    within the tolerance. The nulls must keep theirs too: a row
    whose value became null no longer equals or differs from any
    value, so no comparison could be trusted to see it unchanged.

    Args:
        recorded: The column's sketch the concept records.
        now: Its fresh sketch.

    Returns:
        The codes kept and moved, or None when either sketch records
        no codes or the nulls moved.
    """
    if not recorded.codes or not now.codes:
        return None
    if not held(recorded.nulls, now.nulls, recorded, now):
        return None
    before, after = dict(recorded.codes), dict(now.codes)
    kept = {
        code
        for code, count in before.items()
        if code in after and held(count, after[code], recorded, now)
    }
    return changes.Recoding(
        column=now.column,
        kept=tuple(sorted(kept)),
        moved=tuple(sorted((set(before) | set(after)) - kept)),
    )


def redefinitions(
    recorded: Mapping[str, values.Sketch], fresh: Sequence[values.Sketch]
) -> list[tuple[str, str]]:
    """Lists the columns whose values moved under an unchanged name.

    Args:
        recorded: The sketches the concept records, by column.
        fresh: The columns sketched now.

    Returns:
        Each redefined column with why, in the fresh sketches' order.
        A column sketched only once, as after a rename, is skipped.
    """
    found = []
    for now in fresh:
        before = recorded.get(now.column)
        why = weigh(before, now) if before is not None else ""
        if why:
            found.append((now.column, why))
    return found

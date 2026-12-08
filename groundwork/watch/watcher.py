# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Watcher: reconciling the bundle with the sources it describes.

A reconcile surveys each source, fingerprints what it holds,
re-checks the claims that are due, sketches again the columns whose
concepts record sketches and are due, classifies every change, finds
who depends on it and routes it to a lane. The fact lane writes
through the bundle; the review lane's proposals are collected for a
person. Each reconcile adds a dated entry to log.md and keeps its
cursor in .groundwork/state.json, a dot-path OKF ignores.

Reconcile alone is the truth. A hint, such as the server's drift
signal, calls trigger, which reconciles the one asset it names. The
watch job reads drift signals on its own schedule; no push-based
change event (audit logs, storage notifications) reaches it.

Typical use:

    >>> import datetime
    >>> import pathlib
    >>> import tempfile
    >>> from groundwork.bundle import bundle
    >>> from groundwork.watch import watcher
    >>> moment = datetime.datetime(2026, 12, 1,
    ...                            tzinfo=datetime.timezone.utc)
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     shelf = bundle.Bundle(pathlib.Path(folder))
    ...     report = watcher.Watcher([], shelf, lambda: moment).reconcile()
    ...     (shelf.root / ".groundwork" / "state.json").is_file()
    True
    >>> report.changes
    ()
"""

import dataclasses
import datetime
import json
import pathlib
from collections.abc import Callable, Mapping, Sequence

from groundwork.bundle import bundle
from groundwork.bundle import sketches
from groundwork.core import errors
from groundwork.core import lineage
from groundwork.core import seams
from groundwork.core import values
from groundwork.watch import changes
from groundwork.watch import classify
from groundwork.watch import impact
from groundwork.watch import lanes
from groundwork.watch import leases

CLAIMS = "x-groundwork-claims"
STATE = (".groundwork", "state.json")


@dataclasses.dataclass(frozen=True, slots=True)
class Report:
    """What one reconcile found and did.

    Attributes:
        changes: Every change found, in source and asset order.
        facts: The paths of the concepts written through the bundle.
        proposals: The review lane's proposals, one per change that
            needs a person.
        dependents: Who depends on each change, in change order.
    """

    changes: tuple[changes.Change, ...]
    facts: tuple[str, ...]
    proposals: tuple[str, ...]
    dependents: tuple[impact.Impact, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Survey:
    """What reconciling one source found before anything is routed.

    Attributes:
        changes: The changes classified for the source.
        confirmed: The paths of the concepts whose assets the source
            still holds.
    """

    changes: tuple[changes.Change, ...]
    confirmed: tuple[str, ...]


def claims(concept: values.Concept) -> tuple[values.Claim, ...]:
    """Reads the data claims a concept asserts.

    Claims live in the x-groundwork-claims extension as a list of
    mappings with "kind", "column" and optional "expected" keys.
    Entries without a kind or column are skipped.

    Args:
        concept: The concept.

    Returns:
        The claims, in the order listed.
    """
    listed = concept.extensions.get(CLAIMS)
    if not isinstance(listed, (list, tuple)):
        return ()
    found = []
    for entry in listed:
        if not isinstance(entry, Mapping):
            continue
        kind, column = entry.get("kind"), entry.get("column")
        if not isinstance(kind, str) or not isinstance(column, str):
            continue
        expected = entry.get("expected")
        if isinstance(expected, (list, tuple)):
            listing = tuple(str(value) for value in expected)
        else:
            listing = () if expected is None else (str(expected),)
        found.append(values.Claim(kind=kind, column=column, expected=listing))
    return tuple(found)


def spoken(source: seams.Source) -> str:
    """Names the SQL dialect a source's statements are written in.

    A source whose SQL is not in the default dialect names its own in
    a dialect attribute, as the sqlite source does.

    Args:
        source: The source.

    Returns:
        The dialect the gold SQL about its assets is read in.
    """
    return str(getattr(source, "dialect", lineage.DIALECT))


def combine(reports: Sequence[Report]) -> Report:
    """Joins the reports of several reconciles of one watch into one.

    Targeted reconciles and the full one that follows may find the
    same change; it is kept once, with its dependents, and so are
    facts and proposals.

    Args:
        reports: The reports, in the order the reconciles ran.

    Returns:
        One report holding every distinct change, fact and proposal,
        in first-seen order.
    """
    found: list[changes.Change] = []
    dependents: list[impact.Impact] = []
    facts: list[str] = []
    proposals: list[str] = []
    for report in reports:
        for change, effect in zip(report.changes, report.dependents):
            if change not in found:
                found.append(change)
                dependents.append(effect)
        facts += [path for path in report.facts if path not in facts]
        proposals += [
            text for text in report.proposals if text not in proposals
        ]
    return Report(
        changes=tuple(found),
        facts=tuple(facts),
        proposals=tuple(proposals),
        dependents=tuple(dependents),
    )


def load(file: pathlib.Path) -> dict[str, object]:
    """Reads the cursor state, starting afresh when it is unreadable.

    Args:
        file: The state file.

    Returns:
        The state, or an empty mapping when the file is missing, is
        not JSON or does not hold an object.
    """
    if not file.is_file():
        return {}
    try:
        state = json.loads(file.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return state if isinstance(state, dict) else {}


def section(state: dict[str, object], key: str) -> dict[str, object]:
    """Finds or creates one mapping inside the cursor state.

    Args:
        state: The cursor state, changed in place.
        key: The section's key.

    Returns:
        The section, now held by the state.
    """
    found = state.get(key)
    if not isinstance(found, dict):
        found = {}
        state[key] = found
    return found


class Watcher:
    """Keeps a bundle true to its sources.

    Attributes:
        sources: The sources to reconcile.
        shelf: The bundle the concepts live in.
        clock: Reads the current moment, timezone-aware.
        state: The cursor state file.
        questions: Each evaluation question's name and gold SQL.
    """

    def __init__(
        self,
        sources: Sequence[seams.Source],
        shelf: bundle.Bundle,
        clock: Callable[[], datetime.datetime],
        state: pathlib.Path | None = None,
        questions: Sequence[tuple[str, str]] = (),
    ) -> None:
        """Prepares the watcher; nothing is read yet.

        Args:
            sources: The sources to reconcile.
            shelf: The bundle the concepts live in.
            clock: Reads the current moment, timezone-aware.
            state: The cursor state file; by default
                .groundwork/state.json under the bundle root.
            questions: Each evaluation question's name and gold SQL,
                for impact analysis.
        """
        self.sources = tuple(sources)
        self.shelf = shelf
        self.clock = clock
        self.state = state or shelf.root.joinpath(*STATE)
        self.questions = tuple(questions)

    def reconcile(self, source: str | None = None) -> Report:
        """Reconciles one source, or all of them, with the bundle.

        Writes fact-lane changes and renewed leases through the
        bundle, adds an entry to log.md and updates the cursor.

        Args:
            source: The name of the source to reconcile, or None for
                every source.

        Returns:
            The report of what was found and done.

        Raises:
            groundwork.core.errors.Invalid: No source has the name.
        """
        chosen = self.sources
        if source is not None:
            chosen = tuple(entry for entry in chosen if entry.name == source)
            if not chosen:
                raise errors.Invalid(f"no source named {source!r}")
        return self.sync(chosen, None)

    def trigger(self, asset: str) -> Report:
        """Reconciles the one asset an event or drift signal names.

        Every source is surveyed, so a rename is still recognized, but
        only changes to the named asset are routed, and only its
        concept's claims and lease are considered. The event itself
        is never trusted: the survey decides.

        Args:
            asset: The asset's fully qualified name.

        Returns:
            The report of what was found and done.
        """
        return self.sync(self.sources, asset)

    def survey(
        self,
        source: seams.Source,
        concepts: Sequence[values.Concept],
        now: datetime.datetime,
        asset: str | None,
    ) -> Survey:
        """Surveys, fingerprints, profiles and classifies one source.

        Claims are re-checked, and recorded sketches taken again,
        only for concepts whose lease is due, so a renewal always
        follows a fresh check. A source that cannot sketch is never
        asked to.

        Args:
            source: The source.
            concepts: Every concept in the bundle.
            now: The moment of the sync.
            asset: The only asset to consider, or None for all.

        Returns:
            The source's changes and confirmed concepts.
        """
        assets = list(source.survey())
        present = {entry.name: entry for entry in assets}
        marks = {entry.name: source.fingerprint(entry) for entry in assets}
        bound = []
        profiles: dict[str, values.Profile] = {}
        sketched: dict[str, Sequence[values.Sketch]] = {}
        confirmed = []
        for concept in concepts:
            binding = concept.binding
            if binding is None or binding.source != source.name:
                continue
            bound.append(concept)
            if binding.name not in present or asset not in (
                None,
                binding.name,
            ):
                continue
            confirmed.append(concept.path)
            if not leases.due(concept, now):
                continue
            held = present[binding.name]
            due = claims(concept)
            if due:
                profiles[binding.name] = source.profile(held, due)
            if sketches.recorded(concept) and isinstance(
                source, seams.Sketcher
            ):
                sketched[binding.name] = source.sketch(held)
        found = classify.compare(bound, assets, marks, profiles, sketched)
        if asset is not None:
            found = tuple(
                change
                for change in found
                if asset in (change.asset, change.target)
            )
        return Survey(changes=found, confirmed=tuple(confirmed))

    def sync(
        self, chosen: Sequence[seams.Source], asset: str | None
    ) -> Report:
        """Runs a reconcile over chosen sources and records it.

        Args:
            chosen: The sources to survey.
            asset: The only asset to consider, or None for all.

        Returns:
            The report of what was found and done.
        """
        now = self.clock()
        concepts = self.shelf.load()
        original = {concept.path: concept for concept in concepts}
        current = dict(original)
        found: list[changes.Change] = []
        confirmed: list[str] = []
        for source in chosen:
            surveyed = self.survey(source, concepts, now, asset)
            found.extend(surveyed.changes)
            confirmed.extend(surveyed.confirmed)
        dependents = []
        proposals = []
        held = set()
        dialects = {entry.name: spoken(entry) for entry in self.sources}
        for change in found:
            concept = current.get(change.concept or "")
            effect = impact.dependents(
                change,
                concepts,
                self.questions,
                self.shelf.root,
                dialects.get(change.source, lineage.DIALECT),
            )
            dependents.append(effect)
            outcome = lanes.apply(change, concept, now)
            if isinstance(outcome, values.Concept):
                current[outcome.path] = outcome
            else:
                held.add(change.concept)
            if isinstance(outcome, str) or change.kind is changes.Kind.BROKEN:
                named = effect.concepts + effect.questions
                proposals.append(lanes.propose(change, concept, named))
            if change.kind is changes.Kind.BROKEN:
                held.add(change.concept)
        for path in confirmed:
            if path not in held and current[path].status is not (
                values.Status.DEPRECATED
            ):
                current[path] = leases.renew(current[path], now)
        facts = []
        for path in sorted(current):
            if current[path] != original[path]:
                self.shelf.write(current[path])
                facts.append(path)
        report = Report(
            changes=tuple(found),
            facts=tuple(facts),
            proposals=tuple(proposals),
            dependents=tuple(dependents),
        )
        self.record(report, chosen, asset, now)
        return report

    def record(
        self,
        report: Report,
        chosen: Sequence[seams.Source],
        asset: str | None,
        now: datetime.datetime,
    ) -> None:
        """Adds the log.md entry and moves the cursor for a reconcile.

        Args:
            report: What the reconcile found and did.
            chosen: The sources it surveyed.
            asset: The only asset it considered, or None for all.
            now: The moment of the sync.
        """
        names = ", ".join(source.name for source in chosen) or "no sources"
        scope = f"asset {asset}" if asset is not None else names
        lines = [
            f"Reconciled {scope}: {len(report.changes)} changes,"
            f" {len(report.facts)} facts written,"
            f" {len(report.proposals)} proposals."
        ]
        lines += [
            f"{change.kind.value} {change.source}/{change.asset}"
            for change in report.changes
        ]
        self.shelf.record("\n".join(lines), now.date())
        state = load(self.state)
        stamp = now.isoformat()
        if asset is None:
            cursor = section(state, "sources")
            for source in chosen:
                cursor[source.name] = {"reconciled": stamp}
        else:
            section(state, "triggered")[asset] = stamp
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(
            json.dumps(state, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

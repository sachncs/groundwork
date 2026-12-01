# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Builder: from surveyed sources to a validated bundle of drafts.

The Builder runs the build in order: it surveys each source, takes
each asset's declared facts, drafts its concept, finds its joins,
publishes the concepts, validates the bundle and reports. Human work
is never overwritten: a concept whose current verification is a
person's is kept as it is, and what the build would have written is
recorded in the report as a proposed diff. Keys the build does not
model are carried over, and a rebuild that changes nothing keeps the
original generated event. Every failure is listed in the report.

Typical use:

    >>> import pathlib
    >>> import tempfile
    >>> from groundwork.build import builder
    >>> from groundwork.bundle import bundle
    >>> from groundwork.bundle import validation
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     shelf = bundle.Bundle(pathlib.Path(folder))
    ...     build = builder.Builder([], None, None, shelf,
    ...                             validation.validate)
    ...     report = build.build()
    >>> report.clean(), report.written
    (True, ())
"""

import dataclasses
import datetime
import difflib
from collections.abc import Callable, Mapping, Sequence

from groundwork.build import drafts
from groundwork.build import joins
from groundwork.bundle import bundle
from groundwork.bundle import okf
from groundwork.bundle import trust
from groundwork.bundle import validation
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values

ALL = "all"
CONTENT = ("kind", "title", "description", "body", "tags", "binding")

# A failure in one source or asset must not stop the rest of the build,
# so steps catch every exception; each one is listed in the report and
# none is swallowed.
# pylint: disable=broad-exception-caught


@dataclasses.dataclass(frozen=True, slots=True)
class Failure:
    """One step that failed for a source or an asset.

    Attributes:
        source: The source's name.
        asset: The asset's name, or empty for a source-wide step.
        step: "survey", "draft", "joins" or "publish".
        message: What went wrong, for people.
    """

    source: str
    asset: str
    step: str
    message: str


@dataclasses.dataclass(frozen=True, slots=True)
class Proposal:
    """A change the build would make to a human-reviewed concept.

    Attributes:
        path: The concept ID.
        diff: A unified diff from the file as it is to the file the
            build drafted.
    """

    path: str
    diff: str


@dataclasses.dataclass(frozen=True, slots=True)
class Report:
    """What one build did.

    Attributes:
        written: The concept IDs written.
        kept: The human-reviewed concept IDs left untouched.
        rejected: The join candidates refused, with reasons.
        failures: Every step that failed.
        problems: What validation found in the bundle.
        calls: How many times the writer was called.
        proposals: The diffs proposed for kept concepts.
    """

    written: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()
    rejected: tuple[joins.Rejection, ...] = ()
    failures: tuple[Failure, ...] = ()
    problems: tuple[validation.Problem, ...] = ()
    calls: int = 0
    proposals: tuple[Proposal, ...] = ()

    def clean(self) -> bool:
        """Reports whether the build succeeded.

        Returns:
            True when no step failed and validation found no error.
        """
        return not self.failures and not any(
            problem.severity is validation.Severity.ERROR
            for problem in self.problems
        )


@dataclasses.dataclass(frozen=True, slots=True)
class Tally:
    """The running record of one build, turned into its Report.

    The fields are fixed; the steps of the build append to the lists.

    Attributes:
        concepts: The concepts to publish.
        kept: The human-reviewed concept IDs left untouched.
        rejected: The join candidates refused.
        failures: The steps that failed.
        proposals: The diffs proposed for kept concepts.
    """

    concepts: list[values.Concept] = dataclasses.field(default_factory=list)
    kept: list[str] = dataclasses.field(default_factory=list)
    rejected: list[joins.Rejection] = dataclasses.field(default_factory=list)
    failures: list[Failure] = dataclasses.field(default_factory=list)
    proposals: list[Proposal] = dataclasses.field(default_factory=list)


def unchanged(fresh: values.Concept, old: values.Concept) -> bool:
    """Reports whether a rebuild changed nothing a reader would see.

    Args:
        fresh: The concept just drafted, merged with the old one.
        old: The concept in the bundle.

    Returns:
        True when the content and extensions are the same.
    """
    return dict(fresh.extensions) == dict(old.extensions) and all(
        getattr(fresh, name) == getattr(old, name) for name in CONTENT
    )


def merge(fresh: values.Concept, old: values.Concept | None) -> values.Concept:
    """Carries over what the bundle holds that a draft must keep.

    Extensions the draft does not set, verification history and the
    lease are kept; a rebuild that changes nothing keeps the original
    generated event and status, so trivial runs do not move it.

    Args:
        fresh: The concept just drafted.
        old: The concept at the same path in the bundle, if any.

    Returns:
        The concept to write.
    """
    if old is None:
        return fresh
    merged = dataclasses.replace(
        fresh,
        extensions={**old.extensions, **fresh.extensions},
        verified=old.verified,
        lease=old.lease,
    )
    if unchanged(merged, old):
        return dataclasses.replace(
            merged, generated=old.generated, status=old.status
        )
    return merged


class Builder:
    """Builds draft concepts for sources into a bundle.

    Attributes:
        sources: The sources to build from, by name.
        drafter: Drafts each asset's concept.
        joiner: Makes the Joiner for a source.
        bundle: The bundle written to.
        validator: Checks the bundle folder after publishing.
    """

    def __init__(
        self,
        sources: Sequence[seams.Source],
        drafter: drafts.Drafter,
        joiner: Callable[[seams.Source], joins.Joiner],
        bundle: bundle.Bundle,  # pylint: disable=redefined-outer-name
        validator: Callable[..., Sequence[validation.Problem]],
    ) -> None:
        """Creates the builder.

        Args:
            sources: The sources to build from.
            drafter: Drafts each asset's concept.
            joiner: Makes the Joiner for a source, such as the
                joins.Joiner class.
            bundle: The bundle written to.
            validator: Checks a bundle folder, such as
                validation.validate.
        """
        self.sources = {source.name: source for source in sources}
        self.drafter = drafter
        self.joiner = joiner
        self.bundle = bundle
        self.validator = validator

    def choose(self, name: str | None) -> list[seams.Source]:
        """Picks the sources a build covers.

        Args:
            name: A source's name, or None or "all" for every one.

        Returns:
            The sources, by name.

        Raises:
            groundwork.core.errors.Invalid: No source has that name.
        """
        if name is None or name == ALL:
            return [self.sources[key] for key in sorted(self.sources)]
        if name not in self.sources:
            raise errors.Invalid(f"no source named {name!r}")
        return [self.sources[name]]

    def build(
        self, name: str | None = None, now: datetime.datetime | None = None
    ) -> Report:
        """Builds one source, or all of them, into the bundle.

        Writes concept files, every index.md and an entry in log.md.

        Args:
            name: A source's name, or None or "all" for every one.
            now: The moment recorded in the log, timezone-aware;
                the current moment when not given.

        Returns:
            The report, listing every failure and problem.

        Raises:
            groundwork.core.errors.Invalid: No source has that name.
        """
        chosen = self.choose(name)
        tally = Tally()
        existing = {concept.path: concept for concept in self.bundle.load()}
        surveyed = self.survey(chosen, tally)
        paths = {
            concept.binding.name: concept.path
            for concept in existing.values()
            if concept.binding is not None
        }
        for _, assets in surveyed:
            for asset in assets:
                try:
                    paths.setdefault(asset.name, drafts.place(asset))
                except errors.Invalid:
                    continue
        for source, assets in surveyed:
            for asset in assets:
                self.compose(source, asset, assets, paths, tally)
        written = self.settle(tally, existing)
        moment = now or datetime.datetime.now(datetime.timezone.utc)
        self.bundle.catalog(self.bundle.load())
        names = ", ".join(source.name for source in chosen) or "no sources"
        self.bundle.record(
            f"Built {len(written)} concepts from {names}.", moment.date()
        )
        return Report(
            written=tuple(written),
            kept=tuple(tally.kept),
            rejected=tuple(tally.rejected),
            failures=tuple(tally.failures),
            problems=tuple(self.validator(self.bundle.root)),
            calls=sum(
                len(drafts.batches(asset.columns))
                for _, assets in surveyed
                for asset in assets
            ),
            proposals=tuple(tally.proposals),
        )

    def survey(
        self, sources: Sequence[seams.Source], tally: Tally
    ) -> list[tuple[seams.Source, list[values.Asset]]]:
        """Surveys each source, listing any that fails.

        Args:
            sources: The sources.
            tally: The running record; failures are added to it.

        Returns:
            Each source that answered, with its assets.
        """
        surveyed = []
        for source in sources:
            try:
                surveyed.append((source, list(source.survey())))
            except Exception as failure:
                tally.failures.append(
                    Failure(source.name, "", "survey", describe(failure))
                )
        return surveyed

    def compose(
        self,
        source: seams.Source,
        asset: values.Asset,
        assets: Sequence[values.Asset],
        paths: Mapping[str, str],
        tally: Tally,
    ) -> None:
        """Drafts one asset's concept with its binding and joins.

        Args:
            source: The source that holds the asset.
            asset: The asset.
            assets: Every asset of the same source.
            paths: The concept ID of each asset, by name.
            tally: The running record; the concept, rejected joins
                and failures are added to it.
        """
        try:
            concept = self.drafter.draft(asset)
            binding = values.Binding(
                source=source.name,
                kind=asset.kind,
                name=asset.name,
                fingerprint=source.fingerprint(asset),
            )
            concept = dataclasses.replace(concept, binding=binding)
        except Exception as failure:
            tally.failures.append(
                Failure(source.name, asset.name, "draft", describe(failure))
            )
            return
        try:
            outcome = self.joiner(source).join(asset, assets)
        except Exception as failure:
            # The concept is still written, without joins.
            tally.failures.append(
                Failure(source.name, asset.name, "joins", describe(failure))
            )
            outcome = joins.Outcome()
        tally.rejected.extend(outcome.rejected)
        if outcome.accepted:
            concept = dataclasses.replace(
                concept,
                body=concept.body
                + "\n"
                + joins.section(outcome.accepted, paths),
                extensions={
                    **concept.extensions,
                    joins.EXTENSION: joins.extension(outcome.accepted),
                },
            )
        tally.concepts.append(concept)

    def settle(
        self, tally: Tally, existing: Mapping[str, values.Concept]
    ) -> list[str]:
        """Writes the drafted concepts, sparing human-reviewed ones.

        Args:
            tally: The running record; kept concepts, proposals and
                failures are added to it.
            existing: The bundle's concepts before the build, by ID.

        Returns:
            The concept IDs written.
        """
        written: list[str] = []
        for fresh in tally.concepts:
            old = existing.get(fresh.path)
            concept = merge(fresh, old)
            asset = fresh.binding.name if fresh.binding else ""
            source = fresh.binding.source if fresh.binding else ""
            if fresh.path in written:
                tally.failures.append(
                    Failure(source, asset, "publish", f"{fresh.path} repeats")
                )
                continue
            if old is not None and trust.tier(old) is values.Tier.HUMAN:
                tally.kept.append(fresh.path)
                tally.proposals.append(self.propose(concept))
                continue
            try:
                self.bundle.write(concept)
            except (errors.Error, OSError) as failure:
                tally.failures.append(
                    Failure(source, asset, "publish", describe(failure))
                )
                continue
            written.append(fresh.path)
        return written

    def propose(self, concept: values.Concept) -> Proposal:
        """Writes the diff a build proposes for a kept concept.

        Args:
            concept: The concept the build drafted.

        Returns:
            The unified diff from the file to the drafted text.
        """
        file = self.bundle.file(concept.path)
        original = file.read_text(encoding="utf-8")
        drafted = okf.encode(concept, original)
        name = concept.path + bundle.SUFFIX
        diff = difflib.unified_diff(
            original.splitlines(keepends=True),
            drafted.splitlines(keepends=True),
            fromfile=f"a/{name}",
            tofile=f"b/{name}",
        )
        return Proposal(concept.path, "".join(diff))


def describe(failure: BaseException) -> str:
    """Words a failure for the report.

    Args:
        failure: The exception.

    Returns:
        Its type and message.
    """
    return f"{type(failure).__name__}: {failure}"

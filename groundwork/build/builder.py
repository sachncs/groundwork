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

Query history is opt-in: only a source given a history callable has
its statements read. They are normalized before anything else sees
them, so the writer only ever receives literal-free shapes, and each
recurring shape becomes a draft Attested Computation under metrics/
with its SQL beside it. A draft has no attester, so it can never be
shown as attested; a person adds one when certifying it. When the
history comes with a check, each shape is checked first: one whose
names do not resolve is a failure and is not drafted. Without a
check, shapes are drafted and reported as unchecked.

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
import re
from collections.abc import Callable, Mapping, Sequence

from groundwork.build import drafts
from groundwork.build import history as queries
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
METRICS = "metrics"
COMPUTATION = "Attested Computation"
RUNTIME = "bigquery"
SQL = ".sql"
LIMIT = 20
UNSAFE = re.compile(r"[^a-z0-9]+")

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
        step: "survey", "draft", "joins", "history", "metrics" or
            "publish".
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
        metrics: How many draft metric concepts were written.
        checked: The metric concept IDs whose SQL the history's
            check resolved.
        unchecked: The metric concept IDs whose history has no
            check, so their SQL was not checked.
    """

    written: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()
    rejected: tuple[joins.Rejection, ...] = ()
    failures: tuple[Failure, ...] = ()
    problems: tuple[validation.Problem, ...] = ()
    calls: int = 0
    proposals: tuple[Proposal, ...] = ()
    metrics: int = 0
    checked: tuple[str, ...] = ()
    unchecked: tuple[str, ...] = ()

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
        computations: The normalized SQL of each metric concept, by
            concept ID.
        checked: The metric concept IDs whose SQL was checked.
        unchecked: The metric concept IDs whose SQL was not checked.
        asked: The normalized statements sent to the writer.
    """

    concepts: list[values.Concept] = dataclasses.field(default_factory=list)
    kept: list[str] = dataclasses.field(default_factory=list)
    rejected: list[joins.Rejection] = dataclasses.field(default_factory=list)
    failures: list[Failure] = dataclasses.field(default_factory=list)
    proposals: list[Proposal] = dataclasses.field(default_factory=list)
    computations: dict[str, str] = dataclasses.field(default_factory=dict)
    checked: list[str] = dataclasses.field(default_factory=list)
    unchecked: list[str] = dataclasses.field(default_factory=list)
    asked: list[str] = dataclasses.field(default_factory=list)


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


@dataclasses.dataclass(frozen=True, slots=True)
class History:
    """How to read, and optionally check, one source's query history.

    Attributes:
        read: Returns the raw statements; they are normalized before
            anything else sees them.
        check: Reports whether a normalized statement's names resolve
            in the catalog, without running it; None when the source
            cannot tell, so its metrics are reported as unchecked.
    """

    read: Callable[[], Sequence[str]]
    check: Callable[[str], bool] | None = None


class Builder:
    """Builds draft concepts for sources into a bundle.

    Attributes:
        sources: The sources to build from, by name.
        drafter: Drafts each asset's concept.
        joiner: Makes the Joiner for a source.
        bundle: The bundle written to.
        validator: Checks the bundle folder after publishing.
        history: The query history of each opted-in source, by
            source name.
    """

    def __init__(
        self,
        sources: Sequence[seams.Source],
        drafter: drafts.Drafter,
        joiner: Callable[[seams.Source], joins.Joiner],
        bundle: bundle.Bundle,  # pylint: disable=redefined-outer-name
        validator: Callable[..., Sequence[validation.Problem]],
        history: Mapping[str, History] | None = None,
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
            history: How to read and check each source's query
                history, by source name. Empty by default: history
                is opt-in.
        """
        self.sources = {source.name: source for source in sources}
        self.drafter = drafter
        self.joiner = joiner
        self.bundle = bundle
        self.validator = validator
        self.history = dict(history or {})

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
        for source in chosen:
            if source.name in self.history:
                self.mine(source, tally)
        written = self.settle(tally, existing)
        self.compute(tally, written)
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
            calls=len(tally.asked)
            + sum(
                len(drafts.batches(asset.columns))
                for _, assets in surveyed
                for asset in assets
            ),
            proposals=tuple(tally.proposals),
            metrics=sum(path in tally.computations for path in written),
            checked=tuple(path for path in tally.checked if path in written),
            unchecked=tuple(
                path for path in tally.unchecked if path in written
            ),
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

    def mine(self, source: seams.Source, tally: Tally) -> None:
        """Drafts metric concepts from one source's query history.

        The statements are normalized first; only the normalized
        shapes, the most frequent first and at most twenty, reach the
        writer, one call each.

        Args:
            source: An opted-in source.
            tally: The running record; metric concepts, their SQL,
                checked and unchecked IDs, writer calls and failures
                are added.
        """
        history = self.history[source.name]
        try:
            statements = history.read()
            found = queries.candidates(statements, enabled=True)[:LIMIT]
        except Exception as failure:
            tally.failures.append(
                Failure(source.name, "", "history", describe(failure))
            )
            return
        taken = {concept.path for concept in tally.concepts}
        for candidate in found:
            try:
                resolved = history.check is None or history.check(
                    candidate.statement
                )
                if resolved:
                    tally.asked.append(candidate.statement)
                    concept = self.measure(source, candidate)
            except Exception as failure:
                problem = describe(failure)
            else:
                problem = "names do not resolve"
                if resolved:
                    problem = (
                        f"{concept.path} repeats"
                        if concept.path in taken
                        else ""
                    )
            if problem:
                tally.failures.append(
                    Failure(
                        source.name, candidate.statement, "metrics", problem
                    )
                )
                continue
            taken.add(concept.path)
            tally.concepts.append(concept)
            tally.computations[concept.path] = candidate.statement
            if history.check is None:
                tally.unchecked.append(concept.path)
            else:
                tally.checked.append(concept.path)

    def measure(
        self, source: seams.Source, candidate: queries.Candidate
    ) -> values.Concept:
        """Drafts one metric concept from a normalized statement.

        Args:
            source: The source the statement ran on.
            candidate: The normalized statement and its frequency.

        Returns:
            A DRAFT Attested Computation under metrics/, with runtime
            and computation set and no attester.

        Raises:
            groundwork.core.errors.Invalid: The writer's reply is not
                a JSON object or names no usable metric.
        """
        writer = self.drafter.writer
        ((_, text),) = queries.draft([candidate], writer, enabled=True)
        reply = drafts.parse(text, candidate.statement)
        name = UNSAFE.sub("-", drafts.flat(reply.get("name")).lower())
        name = name.strip("-")
        if not name:
            raise errors.Invalid("the writer named no metric")
        description = drafts.flat(reply.get("description"))
        body = (
            f"# {name}\n\n{description}\n\n"
            f"Computed by [{name}{SQL}]({name}{SQL}), a statement seen"
            f" {candidate.count} times in query history with its"
            " literals replaced by ? placeholders. It has no attester"
            " until a person certifies it.\n"
        )
        return values.Concept(
            path=f"{METRICS}/{name}",
            kind=COMPUTATION,
            title=name,
            description=description,
            body=body,
            generated=values.Event(
                by=f"{self.drafter.producer}/{writer.name}",
                at=self.drafter.clock(),
            ),
            status=values.Status.DRAFT,
            extensions={
                "runtime": RUNTIME,
                "computation": name + SQL,
                "sources": [source.name],
            },
        )

    def compute(self, tally: Tally, written: Sequence[str]) -> None:
        """Writes the SQL file beside each metric concept written.

        Args:
            tally: The running record; failures are added to it.
            written: The concept IDs written.
        """
        for path, statement in tally.computations.items():
            if path not in written:
                continue
            try:
                file = self.bundle.file(path).with_suffix(SQL)
                file.write_text(statement + "\n", encoding="utf-8")
            except (errors.Error, OSError) as failure:
                tally.failures.append(
                    Failure("", path, "publish", describe(failure))
                )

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

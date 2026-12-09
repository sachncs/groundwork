# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Builder: from surveyed sources to a validated bundle of drafts.

The Builder runs the build in order: it surveys each source, takes
each asset's declared facts, drafts its concept, finds its joins,
publishes the concepts, validates the bundle and reports. Human work
is never overwritten: a concept whose current verification is a
person's is kept as it is, and what the build would have written is
recorded in the report as a proposed diff. Keys the build does not
model are carried over, and a rebuild that changes nothing keeps the
original generated event. Every failure is listed in the report,
and a table is never left out for a step that failed on it: a draft
the writer could not give falls back to one without its words, and a
fingerprint that could not be read is left for the next build.

Query history is opt-in: only a source given a history callable has
its statements read. They are normalized before anything else sees
them, so the writer only ever receives literal-free shapes, and each
recurring shape becomes a draft Attested Computation under metrics/
with its SQL beside it. The SQL is the definition: the tables and
columns it reads, and the part each plays, are traced from it against
the source's surveyed columns and recorded in the concept, so a
definition can span many tables. A draft has no attester, so it can
never be shown as attested; a person adds one when certifying it.
When the history comes with a check, each shape is checked first:
one whose names do not resolve is a failure and is not drafted.
Without a check, shapes are drafted and reported as unchecked.

A source can also opt in to sketches: each table's concept records a
summary of every column's values, from a source that can sketch, so
watch can tell later when a column keeps its name but changes what
it holds. Likewise, each table's concept can record samples: up to
samples.LIMIT distinct short values of every text column, from a
source that can sample, so the server finds the column that holds a
value a question names without reading the source; a value any
pack's redaction pattern matches is dropped. Sensitive columns and
restricted tables are never sketched or sampled.

Definitions can also be discovered with no model, as two steps each
source switches on by itself. Mining reads past questions with their
SQL, lifts out the subsets, paths and derived values they share, and
names each by the words of the questions and evidence that used it.
The dictionary step reads the source's column descriptions, profiles
coded values and flags, and follows the keys the joins step accepted,
so a source with no query history still gets definitions. Both write
draft Attested Computations under definitions/<source>/, each with
its SQL, its lineage and the alternatives its words also name.
Builds that read one source many times, as an evaluation's ablations
do, can share a Memo: the dictionary step's proposals and each unit's
traced lineage are then worked out once per source, not once per
build.

The loaded domain packs come in with the drafter. Their glossary and
metric concepts are published as people wrote them, under glossary/
and metrics/, each metric with its .sql and .attest.sql files: their
own generated and verified fields are kept, and a copy in the bundle
that a person reviewed is never overwritten, only proposed a diff.
Their sensitivity rules mark matching columns sensitive and matching
assets restricted in drafts and joins, even where the source did not
mark them; the binding's fingerprint is still the source's own, so
watch sees no change. Their redaction patterns are applied to every
drafted concept's text before it is written.

Typical use:

    >>> import pathlib
    >>> import tempfile
    >>> from groundwork.build import builder, drafts
    >>> from groundwork.bundle import bundle
    >>> from groundwork.bundle import validation
    >>> drafter = drafts.Drafter(None, "groundwork")
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     shelf = bundle.Bundle(pathlib.Path(folder))
    ...     build = builder.Builder([], drafter, None, shelf,
    ...                             validation.validate)
    ...     report = build.build()
    >>> report.clean(), report.written
    (True, ())
"""

import dataclasses
import datetime
import difflib
import hashlib
import re
from collections.abc import Callable, Mapping, Sequence

from groundwork.build import dictionary
from groundwork.build import discovery
from groundwork.build import domain
from groundwork.build import drafts
from groundwork.build import history as queries
from groundwork.build import joins
from groundwork.build import mining
from groundwork.bundle import bundle as bundles
from groundwork.bundle import definition
from groundwork.bundle import okf
from groundwork.bundle import samples
from groundwork.bundle import sketches
from groundwork.bundle import trust
from groundwork.bundle import validation
from groundwork.core import errors
from groundwork.core import lineage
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
        source: The source's name, or the pack's for a pack step.
        asset: The asset's name, or empty for a source-wide step. For
            a pack step, the concept ID, or empty for the whole pack.
        step: "survey", "draft", "fingerprint", "sketch", "sample",
            "joins", "history", "metrics", "discovery", "publish" or
            "packs".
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
        discovered: The definition concept IDs written by mining
            and the dictionary step.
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
    discovered: tuple[str, ...] = ()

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
        adopted: The concepts the packs publish, as people wrote them.
        joined: Each accepted join, with the child asset it is from,
            by source name.
        discovered: The definition concept IDs discovery drafted.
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
    adopted: list[domain.Entry] = dataclasses.field(default_factory=list)
    joined: dict[str, list[tuple[str, joins.Join]]] = dataclasses.field(
        default_factory=dict
    )
    discovered: list[str] = dataclasses.field(default_factory=list)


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


def same(entry: domain.Entry, old: values.Concept) -> bool:
    """Reports whether a pack concept says what the bundle's copy says.

    Args:
        entry: The pack's concept.
        old: The copy in the bundle.

    Returns:
        True when the pack's content and extensions equal the copy's,
        so a reviewed copy needs no proposal; False when they differ
        or the pack's text cannot be read as a concept.
    """
    try:
        fresh = okf.decode(entry.path, entry.text)
    except errors.Invalid:
        return False
    return fresh is not None and unchanged(fresh, old)


def compare(path: str, original: str, drafted: str) -> Proposal:
    """Writes the diff a build proposes for a kept concept.

    Args:
        path: The concept ID.
        original: The file as it is in the bundle.
        drafted: The file the build would have written.

    Returns:
        The unified diff from the original to the drafted text.
    """
    name = path + bundles.SUFFIX
    diff = difflib.unified_diff(
        original.splitlines(keepends=True),
        drafted.splitlines(keepends=True),
        fromfile=f"a/{name}",
        tofile=f"b/{name}",
    )
    return Proposal(path, "".join(diff))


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


class Memo:
    """What builds of one source share, so each is worked out once.

    A memo belongs to one source as it stands: hand it only to
    builds of that source, never across a change to its data.

    Attributes:
        proposals: The dictionary step's proposals, by a digest of
            the assets, joins and dialect they were made from.
        traced: Each unit's recorded lineage, by its SQL; None for
            SQL that does not trace.
    """

    def __init__(self) -> None:
        """Creates an empty memo."""
        self.proposals: dict[str, tuple[discovery.Finding, ...]] = {}
        self.traced: dict[str, Mapping[str, object] | None] = {}


@dataclasses.dataclass(frozen=True, slots=True)
class Steps:
    """The optional steps of one source's build, each switched alone.

    Attributes:
        history: How to read and check its query history, whose
            recurring shapes a writer drafts as metrics; None to
            skip the step.
        past: Returns its past questions with their SQL, mined for
            definitions with no model; None to skip mining.
        dictionary: True to propose definitions from its data
            dictionary, value profiles and keys, with no model and
            no query history.
        sketch: True to record a sketch of every column's values in
            each table's concept, when the source can sketch.
        samples: True to record the distinct short values of every
            text column in each table's concept, when the source can
            sample.
        memo: What builds of this source share; None to work
            everything out afresh.
    """

    history: History | None = None
    past: Callable[[], Sequence[mining.Entry]] | None = None
    dictionary: bool = False
    sketch: bool = False
    samples: bool = False
    memo: Memo | None = None


def proposed(
    source: seams.Source,
    assets: Sequence[values.Asset],
    joined: Sequence[tuple[str, joins.Join]],
    spoken: str,
    memo: Memo | None,
) -> tuple[discovery.Finding, ...]:
    """Proposes the dictionary's definitions, once per memo.

    Args:
        source: The source.
        assets: Its assets, marked and scrubbed.
        joined: Each join the build accepted, with its child asset.
        spoken: The SQL dialect of the source.
        memo: What builds of the source share; None to propose
            afresh.

    Returns:
        What dictionary.propose returns for the same arguments.
    """
    if memo is None:
        return dictionary.propose(source, assets, joined, spoken)
    text = repr((source.name, tuple(assets), tuple(joined), spoken))
    key = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if key not in memo.proposals:
        memo.proposals[key] = dictionary.propose(
            source, assets, joined, spoken
        )
    return memo.proposals[key]


class Builder:
    """Builds draft concepts for sources into a bundle.

    Attributes:
        sources: The sources to build from, by name.
        drafter: Drafts each asset's concept, and holds the loaded
            domain packs whose concepts and rules the build applies.
        joiner: Makes the Joiner for a source.
        bundle: The bundle written to.
        validator: Checks the bundle folder after publishing.
        steps: The optional steps of each source, by source name.
    """

    def __init__(
        self,
        sources: Sequence[seams.Source],
        drafter: drafts.Drafter,
        joiner: Callable[[seams.Source], joins.Joiner],
        bundle: bundles.Bundle,
        validator: Callable[..., Sequence[validation.Problem]],
        steps: Mapping[str, Steps] | None = None,
    ) -> None:
        """Creates the builder.

        Args:
            sources: The sources to build from.
            drafter: Drafts each asset's concept. Its packs, none by
                default, are published and their sensitivity rules
                applied; it is where the packs come in.
            joiner: Makes the Joiner for a source, such as the
                joins.Joiner class.
            bundle: The bundle written to.
            validator: Checks a bundle folder, such as
                validation.validate.
            steps: The optional steps of each source, by source
                name: drafting metrics from query history, mining
                definitions from past questions, and proposing them
                from the data dictionary. Empty by default: every
                optional step is opt-in.
        """
        self.sources = {source.name: source for source in sources}
        self.drafter = drafter
        self.joiner = joiner
        self.bundle = bundle
        self.validator = validator
        self.steps = dict(steps or {})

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

        Writes concept files, every pack's glossary and metrics, every
        index.md and an entry in log.md.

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
        self.adopt(tally)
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
            marked = [self.drafter.mark(asset) for asset in assets]
            for asset in assets:
                self.compose(source, asset, marked, paths, tally)
        catalogs = {
            source.name: catalog(assets) for source, assets in surveyed
        }
        for source in chosen:
            history = self.optional(source).history
            if history is not None:
                self.mine(
                    source, history, tally, catalogs.get(source.name, {})
                )
        for source, assets in surveyed:
            self.discover(source, assets, tally)
        written = self.settle(tally, existing)
        written += self.lay(tally, existing)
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
            discovered=tuple(
                path for path in tally.discovered if path in written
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

        The draft, the joins, the sketches and the samples see the
        columns the packs' rules mark sensitive; the binding's
        fingerprint is the source's own.

        Args:
            source: The source that holds the asset.
            asset: The asset, as the source surveyed it.
            assets: Every asset of the same source, marked by the
                packs' rules.
            paths: The concept ID of each asset, by name.
            tally: The running record; the concept, rejected joins
                and failures are added to it.
        """
        try:
            concept = self.drafter.draft(asset)
        except Exception as failure:
            # The table is still written, without the writer's words.
            tally.failures.append(
                Failure(source.name, asset.name, "draft", describe(failure))
            )
            try:
                concept = self.drafter.plain(asset)
            except Exception:  # Already listed: it fails as the draft did.
                return
        try:
            printed = source.fingerprint(asset)
        except Exception as failure:
            # The concept is still written, with no fingerprint yet.
            tally.failures.append(
                Failure(
                    source.name, asset.name, "fingerprint", describe(failure)
                )
            )
            printed = None
        binding = values.Binding(
            source=source.name,
            kind=asset.kind,
            name=asset.name,
            fingerprint=printed,
        )
        concept = dataclasses.replace(concept, binding=binding)
        concept = self.sketch(source, asset, concept, tally)
        concept = self.sample(source, asset, concept, tally)
        try:
            outcome = self.joiner(source).join(
                self.drafter.mark(asset), assets
            )
        except Exception as failure:
            # The concept is still written, without joins.
            tally.failures.append(
                Failure(source.name, asset.name, "joins", describe(failure))
            )
            outcome = joins.Outcome()
        tally.rejected.extend(outcome.rejected)
        tally.joined.setdefault(source.name, []).extend(
            (asset.name, join) for join in outcome.accepted
        )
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

    def sketch(
        self,
        source: seams.Source,
        asset: values.Asset,
        concept: values.Concept,
        tally: Tally,
    ) -> values.Concept:
        """Records the sketches of an asset's columns in its concept.

        Args:
            source: The source that holds the asset.
            asset: The asset, as the source surveyed it.
            concept: Its drafted concept.
            tally: The running record; a failure is added to it.

        Returns:
            The concept with its sketches, or as it was when the
            source did not opt in, cannot sketch, sketched nothing
            or failed.
        """
        if not self.optional(source).sketch:
            return concept
        if not isinstance(source, seams.Sketcher):
            return concept
        try:
            found = source.sketch(self.drafter.mark(asset))
        except Exception as failure:
            # The concept is still written, without sketches.
            tally.failures.append(
                Failure(source.name, asset.name, "sketch", describe(failure))
            )
            return concept
        if not found:
            return concept
        return dataclasses.replace(
            concept,
            extensions={
                **concept.extensions,
                sketches.KEY: sketches.record(found),
            },
        )

    def sample(
        self,
        source: seams.Source,
        asset: values.Asset,
        concept: values.Concept,
        tally: Tally,
    ) -> values.Concept:
        """Records the short values of an asset's text columns.

        The source reads them from the asset as the packs' rules mark
        it, so a sensitive column or restricted asset is never read,
        and a value any pack's redaction pattern matches is dropped,
        so the bundle holds none of it.

        Args:
            source: The source that holds the asset.
            asset: The asset, as the source surveyed it.
            concept: Its drafted concept.
            tally: The running record; a failure is added to it.

        Returns:
            The concept with its samples, or as it was when the
            source did not opt in, cannot sample, sampled nothing
            or failed.
        """
        if not self.optional(source).samples:
            return concept
        if not isinstance(source, seams.Sampler):
            return concept
        try:
            found = source.samples(self.drafter.mark(asset), samples.LIMIT)
        except Exception as failure:
            # The concept is still written, without samples.
            tally.failures.append(
                Failure(source.name, asset.name, "sample", describe(failure))
            )
            return concept
        clean = self.drafter.redactor.redact
        kept = samples.record(
            {
                column: [value for value in held if clean(value) == value]
                for column, held in found.items()
            }
        )
        if not kept:
            return concept
        return dataclasses.replace(
            concept,
            extensions={**concept.extensions, samples.KEY: kept},
        )

    def settle(
        self, tally: Tally, existing: Mapping[str, values.Concept]
    ) -> list[str]:
        """Writes the drafted concepts, sparing human-reviewed ones.

        Each concept's text is redacted by the packs' patterns first,
        so the bundle and any proposed diff hold none of it.

        Args:
            tally: The running record; kept concepts, proposals and
                failures are added to it.
            existing: The bundle's concepts before the build, by ID.

        Returns:
            The concept IDs written.
        """
        written: list[str] = []
        for drafted in tally.concepts:
            fresh = self.drafter.redact(drafted)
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

    def optional(self, source: seams.Source) -> Steps:
        """Finds the optional steps a source opted in to.

        Args:
            source: The source.

        Returns:
            Its steps; none of them when it opted in to none.
        """
        return self.steps.get(source.name, Steps())

    def mine(
        self,
        source: seams.Source,
        history: History,
        tally: Tally,
        tables: Mapping[str, Sequence[str]],
    ) -> None:
        """Drafts metric concepts from one source's query history.

        The statements are normalized first; only the normalized
        shapes, the most frequent first and at most twenty, reach the
        writer, one call each. Each drafted concept records the
        lineage of its shape, traced against the surveyed tables.

        A shape whose concept ID a pack already publishes is a
        failure: the pack's metric wins.

        Args:
            source: An opted-in source.
            history: How to read and check its query history.
            tally: The running record; metric concepts, their SQL,
                checked and unchecked IDs, writer calls and failures
                are added.
            tables: The column names of each table the source holds,
                by the table's name.
        """
        try:
            statements = history.read()
            found = queries.candidates(statements, enabled=True)[:LIMIT]
        except Exception as failure:
            tally.failures.append(
                Failure(source.name, "", "history", describe(failure))
            )
            return
        taken = {concept.path for concept in tally.concepts}
        taken.update(entry.path for entry in tally.adopted)
        for candidate in found:
            try:
                resolved = history.check is None or history.check(
                    candidate.statement
                )
                if resolved:
                    tally.asked.append(candidate.statement)
                    concept = trace(
                        self.measure(source, candidate),
                        candidate.statement,
                        tables,
                        source.name,
                    )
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

    def discover(
        self,
        source: seams.Source,
        assets: Sequence[values.Asset],
        tally: Tally,
    ) -> None:
        """Drafts the definitions found for one source with no model.

        Mining and the dictionary step run when the source opted in
        to them; a failure in one does not stop the other. Both see
        the columns the packs' rules mark sensitive, and neither
        drafts a definition that reads one or reads a restricted
        asset. A mined definition is drafted only when mining admits
        it: it is no value code of one column, and enough distinct
        past queries support it or the data dictionary confirms it;
        every mined unit, admitted or not, is
        listed in the concept of each table whose columns it reads,
        and one not admitted under each definition sharing its words.
        The packs' redaction patterns are applied to the past
        questions, their evidence and the column descriptions before
        any phrase is taken from them, and a unit whose SQL holds
        text a pattern matches is neither drafted nor listed.

        Args:
            source: The source.
            assets: Its assets, as surveyed.
            tally: The running record; definition concepts and
                failures are added to it, and the concepts of its
                tables are annotated with their past uses.
        """
        steps = self.optional(source)
        if steps.past is None and not steps.dictionary:
            return
        clean = self.drafter.redactor.redact
        marked = [scrub(self.drafter.mark(asset), clean) for asset in assets]
        tables = catalog(marked)
        spoken = dialect(source)
        found: list[discovery.Finding] = []
        held: Sequence[discovery.Finding] = ()
        if steps.past is not None:
            mined = [
                finding
                for finding in self.harvest(source, steps.past, marked, tally)
                if clean(finding.unit.sql) == finding.unit.sql
            ]
            admitted, held = mining.admit(mined, described(marked))
            found += admitted
            tally.concepts[:] = [
                (
                    discovery.annotate(concept, mined)
                    if concept.binding is not None
                    and concept.binding.source == source.name
                    else concept
                )
                for concept in tally.concepts
            ]
        if steps.dictionary:
            joined = tally.joined.get(source.name, [])
            try:
                found += proposed(source, marked, joined, spoken, steps.memo)
            except Exception as failure:
                tally.failures.append(
                    Failure(source.name, "", "discovery", describe(failure))
                )
        event = values.Event(
            by=f"{self.drafter.producer}/discovery", at=self.drafter.clock()
        )
        taken = {concept.path for concept in tally.concepts}
        taken.update(entry.path for entry in tally.adopted)
        traced = discovery.trace(
            [
                finding
                for finding in found
                if clean(finding.unit.sql) == finding.unit.sql
            ],
            source.name,
            spoken,
            tables,
            None if steps.memo is None else steps.memo.traced,
        )
        for concept in discovery.write(
            traced, source.name, spoken, event, held
        ):
            if concept.path in taken:
                tally.failures.append(
                    Failure(
                        source.name,
                        concept.path,
                        "discovery",
                        f"{concept.path} repeats",
                    )
                )
                continue
            tally.concepts.append(concept)
            tally.discovered.append(concept.path)

    def harvest(
        self,
        source: seams.Source,
        past: Callable[[], Sequence[mining.Entry]],
        assets: Sequence[values.Asset],
        tally: Tally,
    ) -> tuple[discovery.Finding, ...]:
        """Mines one source's past questions for the units they share.

        The packs' redaction patterns are applied to each question
        and its evidence before any phrase is taken from them.

        Args:
            source: The source.
            past: Returns its past questions with their SQL.
            assets: Its assets, marked by the packs' rules and with
                their descriptions redacted.
            tally: The running record; a failure is added to it.

        Returns:
            Every unit found, admitted or not; none when mining
            failed.
        """
        clean = self.drafter.redactor.redact
        keys, hidden = guarded(assets)
        try:
            entries = [
                dataclasses.replace(
                    entry,
                    question=clean(entry.question),
                    evidence=clean(entry.evidence),
                )
                for entry in past()
            ]
            return mining.mine(
                entries, catalog(assets), dialect(source), keys, hidden
            )
        except Exception as failure:
            tally.failures.append(
                Failure(source.name, "", "discovery", describe(failure))
            )
            return ()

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
        return compare(concept.path, original, okf.encode(concept, original))

    def adopt(self, tally: Tally) -> None:
        """Reads the concepts every pack publishes.

        Args:
            tally: The running record; the concepts, or a failure for
                a pack that cannot be read, are added to it.
        """
        for loaded in self.drafter.packs:
            try:
                tally.adopted.extend(domain.entries(loaded))
            except Exception as failure:
                tally.failures.append(
                    Failure(loaded.name, "", "packs", describe(failure))
                )

    def lay(
        self, tally: Tally, existing: Mapping[str, values.Concept]
    ) -> list[str]:
        """Writes the packs' concepts as people wrote them.

        Each concept file is copied verbatim, so its own generated
        and verified fields stand, and a metric's .sql and .attest.sql
        go beside it. A copy in the bundle whose current verification
        is a person's is kept as it is: when the pack says something
        else, the diff is proposed instead. A concept ID two packs
        both publish is written once, for the first pack.

        Args:
            tally: The running record; kept concepts, proposals and
                failures are added to it.
            existing: The bundle's concepts before the build, by ID.

        Returns:
            The concept IDs written.
        """
        written: list[str] = []
        seen: set[str] = set()
        for entry in tally.adopted:
            if entry.path in seen:
                tally.failures.append(
                    Failure(entry.pack, entry.path, "packs", "repeats")
                )
                continue
            seen.add(entry.path)
            old = existing.get(entry.path)
            if old is not None and trust.tier(old) is values.Tier.HUMAN:
                tally.kept.append(entry.path)
                if not same(entry, old):
                    original = self.bundle.file(entry.path).read_text(
                        encoding="utf-8"
                    )
                    tally.proposals.append(
                        compare(entry.path, original, entry.text)
                    )
                continue
            try:
                self.copy(entry)
            except (errors.Error, OSError) as failure:
                tally.failures.append(
                    Failure(entry.pack, entry.path, "packs", describe(failure))
                )
                continue
            written.append(entry.path)
        return written

    def copy(self, entry: domain.Entry) -> None:
        """Writes one pack concept and its files into the bundle.

        Args:
            entry: The pack's concept.

        Raises:
            groundwork.core.errors.Invalid: The concept ID is not
                valid in the bundle.
            OSError: A file cannot be written.
        """
        file = self.bundle.file(entry.path)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(entry.text, encoding="utf-8", newline="\n")
        for suffix, text in entry.files.items():
            beside = file.parent / (file.stem + suffix)
            beside.write_text(text, encoding="utf-8", newline="\n")


def catalog(assets: Sequence[values.Asset]) -> dict[str, list[str]]:
    """Lists the columns of every surveyed asset, for tracing SQL.

    Args:
        assets: One source's assets.

    Returns:
        The column names of each asset, by the asset's name.
    """
    return {
        asset.name: [column.name for column in asset.columns]
        for asset in assets
    }


def dialect(source: seams.Source) -> str:
    """Names the SQL dialect a source's statements are written in.

    A source whose SQL is not in the default dialect names its own in
    a dialect attribute, as the sqlite source does.

    Args:
        source: The source.

    Returns:
        The dialect its query history and definitions are read in.
    """
    return str(getattr(source, "dialect", lineage.DIALECT))


def scrub(asset: values.Asset, clean: Callable[[str], str]) -> values.Asset:
    """Redacts the descriptions of an asset's columns.

    Args:
        asset: The asset.
        clean: Redacts one text.

    Returns:
        The asset with each column's description redacted.
    """
    columns = tuple(
        dataclasses.replace(column, description=clean(column.description))
        for column in asset.columns
    )
    return dataclasses.replace(asset, columns=columns)


def described(assets: Sequence[values.Asset]) -> dict[str, str]:
    """Lists what the data dictionary says of each column.

    Args:
        assets: A source's assets, marked by the packs' rules and
            with their descriptions redacted.

    Returns:
        The description of each qualified column that has one, its
        documented values included; none of a sensitive column.
    """
    return {
        f"{asset.name}.{column.name}": column.description
        for asset in assets
        for column in asset.columns
        if column.description and not column.sensitive
    }


def guarded(
    assets: Sequence[values.Asset],
) -> tuple[set[str], set[str]]:
    """Lists the columns discovery must treat with care.

    Args:
        assets: A source's assets, marked by the packs' rules.

    Returns:
        The qualified key columns, which only look rows up, and the
        qualified columns no definition may read: the sensitive ones
        and every column of a restricted asset.
    """
    keys = set()
    hidden = set()
    for asset in assets:
        for column in asset.columns:
            name = f"{asset.name}.{column.name}"
            if column.key:
                keys.add(name)
            if column.sensitive or asset.restricted:
                hidden.add(name)
    return keys, hidden


def trace(
    concept: values.Concept,
    statement: str,
    tables: Mapping[str, Sequence[str]],
    source: str,
) -> values.Concept:
    """Records which tables and columns a drafted definition reads.

    Args:
        concept: The drafted definition.
        statement: Its normalized computation SQL.
        tables: The column names of each table the source holds.
        source: The source's configured name.

    Returns:
        The concept with its lineage recorded, or unchanged when the
        statement names a table or column the survey did not find;
        watch then matches its SQL by name.
    """
    try:
        return definition.derive(concept, statement, tables, source)
    except errors.Invalid:
        return concept


def describe(failure: BaseException) -> str:
    """Words a failure for the report.

    Args:
        failure: The exception.

    Returns:
        Its type and message.
    """
    return f"{type(failure).__name__}: {failure}"

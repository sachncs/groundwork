# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Harness: the bridge evaluation of one corpus, from build to score.

For each database the harness surveys the file, reduces its history
to what novelty compares, and hands the scorer's revealed gold to
everything after it. Each sound held-out question is then retrieved
for and scored once per arm and history condition:

* "none": no past query is read; the bridge arm has only what the
  data dictionary, profiles and keys propose;
* "full": every past query of the database is mined;
* "ablated": for each question, every past query near it is left
  out before mining, so every question is novel by construction.
  Questions whose history subsets are the same share one build.

Novelty is measured against the history the bundle was built from:
with none and ablated every question is novel, and with full it is
the question's own overlap with its database's history. The
question's own label is kept as well, whatever the condition.

On request, the harness also rebuilds each database with decoy
columns, to see how recall holds as the haystack grows, and replays
changes on a copy to see whether watch flags what really breaks. The
replay's bundle sketches every column's values, so watch can see a
code remapped under an unchanged column name.

A whole run can also be scored on a copy of each database that holds
one kind of decoy at one scale, so every arm, condition and budget
is measured in the haystack; and under the "found" schema (see
outline) every arm's budget pays for the schema its notes reach, as
a warehouse too large to show whole would make it. The gold is
settled on the original database; the decoys add columns, never
rows, so every gold query reads the same rows on the copy.

Questions whose history subsets are the same are scored together,
and their bundle is let go once they are, so an ablated run over a
large haystack holds only the bundles it is scoring.

The harness arm retrieves from the very shelf the bridge arm builds
under each condition, so its bundle never differs from the bridge
arm's; only how it retrieves does.

Typical use:

    result = harness.run(corpus, harness.Options(), folder)
"""

import dataclasses
import pathlib
from collections.abc import Mapping, Sequence

from groundwork.build import builder
from groundwork.core import errors
from groundwork.evaluation.bridge import corpus as corpora
from groundwork.evaluation.bridge import gold
from groundwork.evaluation.bridge import haystack
from groundwork.evaluation.bridge import novelty
from groundwork.evaluation.bridge import outline
from groundwork.evaluation.bridge import replay
from groundwork.evaluation.bridge import scoring
from groundwork.evaluation.bridge import shelves
from groundwork.sources import sqlite

NONE = "none"
FULL = "full"
ABLATED = "ablated"
MODES = (NONE, FULL, ABLATED)
NOVEL = "novel"
NEAR = "near"
SCALES = haystack.SCALES


@dataclasses.dataclass(frozen=True, slots=True)
class Options:
    """What one bridge evaluation runs.

    Attributes:
        arms: The arms to build, from shelves.ARMS.
        modes: The history conditions, from MODES.
        databases: The databases to evaluate; all when empty.
        haystack: True to rebuild with decoy columns.
        scales: The decoys per real column of each rebuild.
        replay: True to replay changes on a copy.
        seed: The seed for every random choice and resample.
        resamples: How many bootstrap resamples each comparison draws.
        budgets: The token budgets every arm's context is scored
            within.
        schema: "full" or "found", as outline describes them.
        decoys: The kind of decoy every trial is scored among,
            "synonym" or "stale"; "" to score on the databases as
            they are.
        scale: Decoys per real column, when decoys are asked for.
    """

    arms: tuple[str, ...] = shelves.ARMS
    modes: tuple[str, ...] = MODES
    databases: tuple[str, ...] = ()
    haystack: bool = False
    scales: tuple[int, ...] = SCALES
    replay: bool = False
    seed: int = 7
    resamples: int = 2000
    budgets: tuple[int, ...] = scoring.BUDGETS
    schema: str = outline.FULL
    decoys: str = ""
    scale: int = 10


@dataclasses.dataclass(frozen=True, slots=True)
class Trial:
    """One sound question scored for one arm under one condition.

    Attributes:
        database: The question's database.
        name: The question's id.
        arm: The arm.
        mode: The history condition.
        novelty: "novel" or "near", against the history the bundle
            was built from.
        intrinsic: "novel" or "near", against the database's whole
            history.
        shape: The shape of its gold SQL.
        difficulty: The corpus's difficulty label.
        score: How the arm's retrieval scored.
    """

    database: str
    name: str
    arm: str
    mode: str
    novelty: str
    intrinsic: str
    shape: str
    difficulty: str
    score: scoring.Score


@dataclasses.dataclass(frozen=True, slots=True)
class Straw:
    """Recall at five for one arm in one haystack.

    Attributes:
        database: The database.
        arm: The arm.
        kind: "synonym" or "stale".
        scale: Decoys per real column asked for.
        injected: Decoy columns added.
        real: Real columns the database has.
        recalls: Each sound question's link recall at five.
    """

    database: str
    arm: str
    kind: str
    scale: int
    injected: int
    real: int
    recalls: tuple[float, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Result:
    """Everything one bridge evaluation found.

    Attributes:
        options: What was run.
        trials: Every scored trial.
        noisy: Every held-out question left out as noisy.
        overlaps: Each sound question's overlap with its database's
            whole history, by database and id.
        straws: The haystack results.
        outcomes: Each change replayed, with its database.
        failures: What any build reported failing, for people.
        skipped: Each column the value lookup could not read, with
            its database and the reason.
        copies: Each database's decoy copy the trials were scored
            on, when decoys were asked for.
    """

    options: Options
    trials: tuple[Trial, ...] = ()
    noisy: tuple[gold.Gold, ...] = ()
    overlaps: Mapping[tuple[str, str], novelty.Overlap] = dataclasses.field(
        default_factory=dict
    )
    straws: tuple[Straw, ...] = ()
    outcomes: tuple[tuple[str, replay.Outcome], ...] = ()
    failures: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    copies: tuple[tuple[str, haystack.Stack], ...] = ()


def subset(
    mode: str,
    history: Sequence[corpora.Record],
    overlap: novelty.Overlap,
) -> tuple[corpora.Record, ...]:
    """Picks the past questions a bundle is built from.

    Args:
        mode: The history condition.
        history: The database's whole history.
        overlap: The question's overlap with that history.

    Returns:
        None of it, all of it, or all of it but the past queries
        near the question.
    """
    if mode == NONE:
        return ()
    if mode == FULL:
        return tuple(history)
    near = set(overlap.near)
    return tuple(record for record in history if record.name not in near)


@dataclasses.dataclass(frozen=True, slots=True)
class Scene:
    """One database ready to score: its file, history and gold.

    Attributes:
        database: The database's name.
        file: Its file.
        history: Its past questions.
        sound: Its sound held-out questions' gold.
        noisy: Its noisy held-out questions' gold.
        overlaps: Each sound question's overlap with the history.
    """

    database: str
    file: pathlib.Path
    history: tuple[corpora.Record, ...]
    sound: tuple[gold.Gold, ...]
    noisy: tuple[gold.Gold, ...]
    overlaps: Mapping[str, novelty.Overlap]


def stage(source: corpora.Corpus, database: str) -> Scene:
    """Settles one database's gold and measures its novelty.

    This is where the scorer reveals the held-out questions.

    Args:
        source: The corpus.
        database: The database's name.

    Returns:
        The scene.

    Raises:
        groundwork.core.errors.Invalid: The corpus is malformed or
            has no such database.
    """
    file = source.file(database)
    reader = sqlite.Sqlite(database, file)
    catalog = builder.catalog(reader.survey())
    history = source.history(database)
    pasts = novelty.trace(history, catalog, reader.dialect)
    bridges = source.bridges(database)
    settled = [
        gold.settle(record, reader, catalog, bridges)
        for record in scoring.held(source, database)
    ]
    sound = tuple(entry for entry in settled if not entry.noise)
    return Scene(
        database=database,
        file=file,
        history=history,
        sound=sound,
        noisy=tuple(entry for entry in settled if entry.noise),
        overlaps={
            entry.record.name: novelty.measure(
                entry.found, entry.record.question, pasts, reader.dialect
            )
            for entry in sound
        },
    )


def batches(
    scene: Scene, mode: str
) -> list[tuple[tuple[corpora.Record, ...], list[int]]]:
    """Groups a database's sound questions by the history they mine.

    Args:
        scene: The database.
        mode: The history condition.

    Returns:
        Each distinct history subset, with the places of the
        questions built from it, in order of first use.
    """
    found: dict[tuple[str, ...], tuple[tuple[corpora.Record, ...], list[int]]]
    found = {}
    for place, settled in enumerate(scene.sound):
        overlap = scene.overlaps[settled.record.name]
        records = subset(mode, scene.history, overlap)
        named = tuple(record.name for record in records)
        found.setdefault(named, (records, []))[1].append(place)
    return list(found.values())


def score(
    scene: Scene, options: Options, store: shelves.Shelves
) -> list[Trial]:
    """Scores every sound question of one database for every run.

    The questions that mine the same history are scored together,
    and their bundle is let go once they are.

    Args:
        scene: The database.
        options: What to run.
        store: Where bundles are built.

    Returns:
        One trial per question, arm and history condition, by
        condition, question and arm.
    """
    placed: dict[tuple[int, int, int], Trial] = {}
    for turn, mode in enumerate(options.modes):
        for records, places in batches(scene, mode):
            kept = {record.name for record in records}
            for place in places:
                settled = scene.sound[place]
                overlap = scene.overlaps[settled.record.name]
                novel = not set(overlap.near) & kept
                for order, arm in enumerate(options.arms):
                    shelf = store.shelf(scene.file, arm, records)
                    placed[(turn, place, order)] = Trial(
                        database=scene.database,
                        name=settled.record.name,
                        arm=arm,
                        mode=mode,
                        novelty=NOVEL if novel else NEAR,
                        intrinsic=NOVEL if overlap.novel() else NEAR,
                        shape=settled.shape,
                        difficulty=settled.record.difficulty,
                        score=scoring.score(
                            settled,
                            shelf,
                            arm,
                            options.budgets,
                            options.schema,
                        ),
                    )
            if records:
                store.drop(scene.file, records)
    return [placed[place] for place in sorted(placed)]


def decoyed(
    scene: Scene, options: Options, folder: pathlib.Path
) -> tuple[Scene, haystack.Stack | None]:
    """Moves a database's scoring onto its decoy copy, when asked.

    Args:
        scene: The database.
        options: What to run; its decoys, scale and seed apply.
        folder: Where the copy is written.

    Returns:
        The scene over the copy, and the copy; the scene as it is,
        and None, when no decoys were asked for.
    """
    if not options.decoys:
        return scene, None
    copy = haystack.inject(
        scene.file,
        folder / scene.database,
        options.decoys,
        options.scale,
        options.seed,
    )
    return dataclasses.replace(scene, file=copy.file), copy


def plain(
    options: Options, history: Sequence[corpora.Record]
) -> tuple[corpora.Record, ...]:
    """Picks the history the haystack and replay builds mine.

    Args:
        options: What to run.
        history: The database's whole history.

    Returns:
        The whole history when the full condition is run, else none.
    """
    return tuple(history) if FULL in options.modes else ()


def stack(
    scene: Scene,
    options: Options,
    store: shelves.Shelves,
    folder: pathlib.Path,
) -> list[Straw]:
    """Scores recall at five as decoys grow, for every arm and kind.

    Args:
        scene: The database.
        options: What to run.
        store: Where bundles are built.
        folder: Where the decoy copies are written.

    Returns:
        One straw per arm, decoy kind and scale.
    """
    straws = []
    records = plain(options, scene.history)
    for kind in haystack.KINDS:
        for scale in options.scales:
            copy = haystack.inject(
                scene.file,
                folder / scene.database / f"{kind}{scale}",
                kind,
                scale,
                options.seed,
            )
            for arm in options.arms:
                shelf = store.shelf(copy.file, arm, records)
                recalls = tuple(
                    scoring.score(settled, shelf, arm).recall[
                        scoring.TOPS.index(scoring.COVER)
                    ]
                    for settled in scene.sound
                )
                straws.append(
                    Straw(
                        scene.database,
                        arm,
                        kind,
                        scale,
                        copy.injected,
                        copy.real,
                        recalls,
                    )
                )
    return straws


def run(
    source: corpora.Corpus, options: Options, folder: pathlib.Path
) -> Result:
    """Runs the bridge evaluation over a corpus.

    Args:
        source: The corpus.
        options: What to run.
        folder: A working folder for bundles and database copies.

    Returns:
        The result.

    Raises:
        groundwork.core.errors.Invalid: The corpus is malformed, a
            database is missing, or an arm or condition is unknown.
    """
    unknown = sorted(
        set(options.arms) - set(shelves.ARMS) | set(options.modes) - set(MODES)
    )
    if unknown:
        raise errors.Invalid(f"unknown arms or conditions: {unknown}")
    check(options)
    store = shelves.Shelves(folder / "shelves")
    trials: list[Trial] = []
    noisy: list[gold.Gold] = []
    overlaps: dict[tuple[str, str], novelty.Overlap] = {}
    straws: list[Straw] = []
    outcomes: list[tuple[str, replay.Outcome]] = []
    copies: list[tuple[str, haystack.Stack]] = []
    for database in options.databases or source.databases():
        scene = stage(source, database)
        noisy.extend(scene.noisy)
        overlaps.update(
            ((database, name), overlap)
            for name, overlap in scene.overlaps.items()
        )
        scored, copy = decoyed(scene, options, folder / "decoys")
        if copy is not None:
            copies.append((database, copy))
        trials.extend(score(scored, options, store))
        if options.haystack:
            straws.extend(stack(scene, options, store, folder / "haystack"))
        if options.replay:
            shelf = store.shelf(
                scene.file,
                shelves.BRIDGE,
                plain(options, scene.history),
                sketch=True,
            )
            for kind in replay.KINDS:
                outcome = replay.replay(
                    scene.file,
                    folder / "replay" / database / kind,
                    kind,
                    scene.sound,
                    shelf,
                )
                if outcome is not None:
                    outcomes.append((database, outcome))
    return Result(
        options=options,
        trials=tuple(trials),
        noisy=tuple(noisy),
        overlaps=overlaps,
        straws=tuple(straws),
        outcomes=tuple(outcomes),
        failures=store.reported(),
        skipped=store.skipped(),
        copies=tuple(copies),
    )


def check(options: Options) -> None:
    """Refuses options no run can honour, before anything is built.

    Args:
        options: What to run.

    Raises:
        groundwork.core.errors.Invalid: The schema setting or the
            kind of decoy is unknown, the scale is below one, or a
            budget is not positive.
    """
    if options.schema not in outline.SCHEMAS:
        raise errors.Invalid(
            f"schema {options.schema!r} is not one of {outline.SCHEMAS}"
        )
    if options.decoys and options.decoys not in haystack.KINDS:
        raise errors.Invalid(
            f"decoys {options.decoys!r} are not one of {haystack.KINDS}"
        )
    if options.decoys and options.scale < 1:
        raise errors.Invalid(f"a scale of {options.scale} adds no decoys")
    if not options.budgets or min(options.budgets) < 1:
        raise errors.Invalid(f"budgets {options.budgets} are not positive")

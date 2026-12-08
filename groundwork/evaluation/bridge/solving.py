# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Solving: a model writes SQL for each held-out question, per arm.

The retrieval score says whether the right columns were found; this
says whether a model then writes a query that returns the right
rows. For each sound held-out question of each database, every arm
gathers its context (see the context module), the model writes one
SQLite query from it, and the query runs read-only against the
database and is ruled on against the gold rows (see execution).

The table, evidence and bare arms read no history, so each runs once.
The bridge and harness arms run once per history condition, from the
bundle the bridge harness builds: from no past query, from all of
them, or from all but those near the question.

The agent arm runs once per history condition too, over the same
bundle: there the model is handed the schema and retrieval's steps as
tools instead of notes, calls them in its own order within the same
budget and a cap on its calls, and ends with its query (see agent).
Each call is kept in the trial's trace. It needs a speaker, a model
that takes turns with tools, and runs only when asked for.

How much schema every arm shows is set once for the run (see
outline): the whole schema, free, or only the tables and columns
each arm's own retrieval reached, counted in its budget. The agent
arm under "found" starts with no schema and is shown, beside each
tool's answer, the schema of the tables and columns that answer
names for the first time, charged to the same budget. On request
every question is also asked of a copy of its database that holds
one kind of decoy at one scale (see haystack); the gold rows are
read from the original, and the decoys add columns, never rows.

On request each database is also renamed (see rename): its tables
and columns become tokens, its gold SQL, history and dictionary are
rewritten to match, and the bare and bridge arms run again on the
copy, and so does the harness arm. A gold whose rewrite does not
return the same rows is left out of the renamed runs, and listed.

Every reply comes from the writer it is handed. A model that fails
on one question, or runs past its deadline, or retrieval that fails
on it, leaves that question unanswered: the trial is recorded with
the reason, counts as wrong, and the run goes on to the next.
Wrapped in a Memo, a run can be stopped and started again, and a
limit on the questions per database lets it grow in chunks: each
rerun asks the model only what it has not answered before, the
unanswered questions among them.

Typical use:

    writer = memo.Memo(model, cache, {"temperature": 0.0})
    result = solving.run(corpus, writer, solving.Options(), folder)
"""

import dataclasses
import pathlib
from collections.abc import Callable, Sequence

from groundwork.core import errors
from groundwork.core import seams
from groundwork.evaluation.bridge import agent
from groundwork.evaluation.bridge import context
from groundwork.evaluation.bridge import corpus as corpora
from groundwork.evaluation.bridge import determinism
from groundwork.evaluation.bridge import execution
from groundwork.evaluation.bridge import gold
from groundwork.evaluation.bridge import harness
from groundwork.evaluation.bridge import haystack
from groundwork.evaluation.bridge import novelty
from groundwork.evaluation.bridge import outline
from groundwork.evaluation.bridge import rename
from groundwork.evaluation.bridge import shelves
from groundwork.evaluation.bridge import speaker as speakers
from groundwork.sources import sqlite

ORIGINAL = "original"
RENAMED = "renamed"
VARIANTS = (ORIGINAL, RENAMED)
RENAMES = (context.BARE, context.BRIDGE, context.HARNESS)
AGENT = agent.AGENT
ARMS = (*context.ARMS, AGENT)
MINES = (*shelves.MINES, AGENT)
UNANSWERED = "unanswered"
OUTCOMES = (*execution.OUTCOMES, UNANSWERED)


@dataclasses.dataclass(frozen=True, slots=True)
class Options:
    """What one solving run asks.

    Attributes:
        arms: The arms, from ARMS; the agent arm only when asked
            for.
        modes: The bridge, harness and agent arms' history
            conditions, from harness.MODES.
        databases: The databases to ask about; all when empty.
        renamed: True to run the bare, bridge and harness arms on a
            renamed copy as well.
        budget: The whitespace tokens every arm's notes share; the
            agent arm's tool answers share as many.
        steps: The most tool calls the agent arm's model may make
            for one question.
        deadline: The most seconds a query may run.
        limit: The most sound questions asked per database, in file
            order; zero for all.
        seed: The seed for every resample and every decoy.
        resamples: How many bootstrap resamples each comparison
            draws.
        schema: "full" or "found", as outline describes them.
        decoys: The kind of decoy every question is asked among,
            "synonym" or "stale"; "" to ask of the databases as they
            are.
        scale: Decoys per real column, when decoys are asked for.
    """

    arms: tuple[str, ...] = context.ARMS
    modes: tuple[str, ...] = harness.MODES
    databases: tuple[str, ...] = ()
    renamed: bool = False
    budget: int = context.BUDGET
    steps: int = agent.STEPS
    deadline: float = execution.DEADLINE
    limit: int = 0
    seed: int = 7
    resamples: int = 2000
    schema: str = outline.FULL
    decoys: str = ""
    scale: int = 10


@dataclasses.dataclass(frozen=True, slots=True)
class Trial:
    """One question asked of the model through one arm.

    Attributes:
        database: The question's database.
        name: The question's id.
        arm: The arm.
        mode: The history condition; "none" for the arms that read
            no history.
        variant: "original" or "renamed".
        novelty: "novel" or "near", against the history the arm's
            bundle was built from.
        intrinsic: "novel" or "near", against the database's whole
            history.
        shape: The shape of its gold SQL.
        difficulty: The suite's difficulty label.
        outcome: "correct", "wrong", "error" or "timeout" as
            execution rules; "unanswered" when the model gave no
            reply.
        spent: The whitespace tokens charged to the budget: the
            arm's notes, or the agent arm's tool answers, with the
            schema shown under "found".
        sql: The query the model wrote.
        detail: Why it failed, for people.
        trace: Each tool call the agent arm's model made, in order,
            with the text it was handed back; empty for every other
            arm.
    """

    database: str
    name: str
    arm: str
    mode: str
    variant: str
    novelty: str
    intrinsic: str
    shape: str
    difficulty: str
    outcome: str
    spent: int = 0
    sql: str = ""
    detail: str = ""
    trace: tuple[agent.Step, ...] = ()

    def correct(self) -> bool:
        """Reports whether the query returned the gold rows.

        Returns:
            True when the outcome is "correct".
        """
        return self.outcome == execution.CORRECT

    def unanswered(self) -> bool:
        """Reports whether the model gave no reply to be ruled on.

        Returns:
            True when the model failed or ran past its deadline, so
            a rerun asks it again.
        """
        return self.outcome == UNANSWERED


@dataclasses.dataclass(frozen=True, slots=True)
class Models:
    """The models a run asks.

    Attributes:
        writer: Writes one query from a prompt, for every arm but
            the agent.
        speak: Takes the agent arm's turns with tools; None when no
            agent arm runs.
    """

    writer: seams.Writer
    speak: speakers.Speak | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Case:
    """One sound held-out question, ready to ask.

    Attributes:
        settled: Its gold.
        sql: Its gold SQL over the variant asked about.
        rows: The rows that SQL returns.
        sort: True when the gold orders its rows, so order counts.
        overlap: Its overlap with the database's whole history.
    """

    settled: gold.Gold
    sql: str
    rows: tuple[tuple[object, ...], ...]
    sort: bool
    overlap: novelty.Overlap


@dataclasses.dataclass(frozen=True, slots=True)
class Setting:
    """One variant of one database, ready to ask about.

    Attributes:
        database: The database's name.
        variant: "original" or "renamed".
        file: Its file.
        schema: Its schema, as every arm shows it.
        history: Its past questions, over this variant.
        cases: Its questions, over this variant.
    """

    database: str
    variant: str
    file: pathlib.Path
    schema: str
    history: tuple[corpora.Record, ...]
    cases: tuple[Case, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Result:
    """Everything one solving run found.

    Attributes:
        options: What was run.
        model: The name of the model that wrote the SQL.
        trials: Every question asked, per arm and condition.
        noisy: How many held-out questions were noisy and left out.
        unrenamed: Each question left out of the renamed runs, as
            its database, id and the reason.
        failures: What any build reported failing, for people.
        skipped: Each column the value lookup could not read, with
            its database and the reason.
        repeated: What asking a sample of prompts again found, when
            the determinism check was asked for.
    """

    options: Options
    model: str
    trials: tuple[Trial, ...] = ()
    noisy: int = 0
    unrenamed: tuple[tuple[str, str, str], ...] = ()
    failures: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    repeated: determinism.Determinism | None = None


def schema(file: pathlib.Path) -> str:
    """Writes a database file's schema as every arm shows it.

    Args:
        file: The database file.

    Returns:
        Its CREATE TABLE statements.
    """
    return outline.schema(sqlite.Sqlite(file.stem, file).survey())


def original(scene: harness.Scene, options: Options) -> Setting:
    """Readies a database's sound questions as they are.

    Args:
        scene: The database, its gold settled.
        options: What to run; its limit and deadline apply.

    Returns:
        The original setting; a question whose gold no longer runs
        within the deadline is left out.
    """
    chosen = scene.sound[: options.limit] if options.limit else scene.sound
    cases = []
    for settled in chosen:
        sql = settled.record.sql
        try:
            rows = execution.execute(scene.file, sql, options.deadline)
        except errors.Error:
            continue
        cases.append(
            Case(
                settled,
                sql,
                rows,
                execution.ordered(sql),
                scene.overlaps[settled.record.name],
            )
        )
    return Setting(
        database=scene.database,
        variant=ORIGINAL,
        file=scene.file,
        schema=schema(scene.file),
        history=scene.history,
        cases=tuple(cases),
    )


def decoyed(
    setting: Setting, folder: pathlib.Path, options: Options
) -> Setting:
    """Moves a setting onto a copy of its database with decoys.

    The gold rows were read from the original; the decoys add
    columns, never rows, so the gold reads the same rows on the copy.

    Args:
        setting: The setting.
        folder: Where the copy is written.
        options: What to run; its decoys, scale and seed apply.

    Returns:
        The setting over the copy, with the copy's schema; the
        setting as it is when no decoys were asked for.
    """
    if not options.decoys:
        return setting
    copy = haystack.inject(
        setting.file, folder, options.decoys, options.scale, options.seed
    )
    return dataclasses.replace(
        setting, file=copy.file, schema=schema(copy.file)
    )


def renamed(
    setting: Setting, folder: pathlib.Path, options: Options
) -> tuple[Setting, list[tuple[str, str, str]]]:
    """Readies the same questions over a renamed copy.

    Args:
        setting: The original setting.
        folder: Where the copy is written.
        options: What to run; its deadline applies.

    Returns:
        The renamed setting, and each question left out of it with
        the reason: its gold could not be rewritten, or the rewrite
        returns other rows.

    Raises:
        groundwork.core.errors.Invalid: The database cannot be
            renamed.
    """
    variant = rename.rename(setting.file, folder)
    assert variant.file is not None
    history = []
    for record in setting.history:
        try:
            sql = variant.sql(record.sql)
        except errors.Invalid:
            continue
        words = variant.words(record.evidence, bare=True)
        history.append(dataclasses.replace(record, sql=sql, evidence=words))
    cases = []
    dropped = []
    for case in setting.cases:
        name = case.settled.record.name
        try:
            sql = variant.sql(case.sql)
            rows = execution.execute(variant.file, sql, options.deadline)
        except errors.Error as failure:
            dropped.append((setting.database, name, str(failure)))
            continue
        if not execution.match(case.rows, rows, case.sort):
            dropped.append((setting.database, name, "other rows"))
            continue
        cases.append(dataclasses.replace(case, sql=sql, rows=rows))
    chosen = Setting(
        database=setting.database,
        variant=RENAMED,
        file=variant.file,
        schema=schema(variant.file),
        history=tuple(history),
        cases=tuple(cases),
    )
    return chosen, dropped


def runs(arms: Sequence[str], modes: Sequence[str]) -> list[tuple[str, str]]:
    """Lists each arm with each history condition it runs under.

    Args:
        arms: The arms.
        modes: The history conditions of the arms that mine history.

    Returns:
        The bridge and harness arms once per condition; every other
        arm once, under "none".
    """
    found = []
    for arm in arms:
        if arm in MINES:
            found += [(arm, mode) for mode in modes]
        else:
            found.append((arm, harness.NONE))
    return found


def ask(
    setting: Setting,
    case: Case,
    pair: tuple[str, str],
    shelf: shelves.Shelf | None,
    models: Models,
    options: Options,
) -> Trial:
    """Asks the model one question through one arm and rules on it.

    Args:
        setting: The database variant.
        case: The question.
        pair: The arm and the history condition its bundle was
            built under.
        shelf: The arm's bundle; None for the evidence and bare arms.
        models: The model, as a writer and as a speaker.
        options: What to run; its budget, step cap and deadline
            apply.

    Returns:
        The trial. A model that fails, or runs past its deadline,
        or a tool that breaks, leaves it unanswered, with the reason
        as its detail.
    """
    arm, mode = pair
    record = case.settled.record
    read = harness.subset(mode, setting.history, case.overlap)
    kept = {past.name for past in read} if arm in MINES else set()
    near = bool(set(case.overlap.near) & kept)
    trace: tuple[agent.Step, ...] = ()
    if arm == AGENT:
        tried, spent, trace = converse(setting, case, shelf, models, options)
    else:
        tried, spent = write(setting, case, arm, shelf, models.writer, options)
    return Trial(
        database=setting.database,
        name=record.name,
        arm=arm,
        mode=mode,
        variant=setting.variant,
        novelty=harness.NEAR if near else harness.NOVEL,
        intrinsic=harness.NOVEL if case.overlap.novel() else harness.NEAR,
        shape=case.settled.shape,
        difficulty=record.difficulty,
        outcome=tried.outcome,
        spent=spent,
        sql=tried.sql,
        detail=tried.detail,
        trace=trace,
    )


def write(
    setting: Setting,
    case: Case,
    arm: str,
    shelf: shelves.Shelf | None,
    writer: seams.Writer,
    options: Options,
) -> tuple[execution.Attempt, int]:
    """Has the model write its query from an arm's context.

    Args:
        setting: The database variant.
        case: The question.
        arm: Any arm but the agent.
        shelf: The arm's bundle; None for the evidence and bare arms.
        writer: The model.
        options: What to run; its budget and deadline apply.

    Returns:
        The attempt, and the tokens the arm's notes took. Retrieval
        or a model that fails leaves the question unanswered, with
        the reason; the run goes on to the next question.
    """
    record = case.settled.record
    try:
        if options.schema == outline.FOUND:
            shown = context.reached(
                arm, record.question, shelf, record.evidence, options.budget
            )
        else:
            shown = context.gather(
                arm,
                record.question,
                setting.schema,
                shelf,
                record.evidence,
                options.budget,
            )
    except errors.Error as failure:
        return execution.Attempt("", UNANSWERED, f"retrieval: {failure}"), 0
    try:
        reply = writer.write(shown.prompt(record.question))
    except errors.Error as failure:
        tried = execution.Attempt("", UNANSWERED, f"model: {failure}")
    else:
        tried = execution.attempt(
            setting.file, reply, case.rows, case.sort, options.deadline
        )
    return tried, shown.spent


def converse(
    setting: Setting,
    case: Case,
    shelf: shelves.Shelf | None,
    models: Models,
    options: Options,
) -> tuple[execution.Attempt, int, tuple[agent.Step, ...]]:
    """Has the model drive retrieval's steps, then write its query.

    Args:
        setting: The database variant.
        case: The question.
        shelf: The bundle the bridge arm built under the condition.
        models: The model; its speaker takes the turns.
        options: What to run; its budget, step cap and deadline
            apply.

    Returns:
        The attempt, the tokens the tools' answers took, and each
        call. A model that fails, or a tool that breaks, leaves the
        question unanswered.

    Raises:
        groundwork.core.errors.Invalid: There is no bundle or no
            speaker.
    """
    if shelf is None or models.speak is None:
        raise errors.Invalid("the agent arm needs a bundle and a speaker")
    tools = agent.Tools.over(shelf, setting.file)
    found = options.schema == outline.FOUND
    talker = agent.Agent(
        models.speak,
        options.budget,
        options.steps,
        shelf.assets if found else None,
    )
    record = case.settled.record
    shown = "" if found else setting.schema
    talk = talker.talk(record.question, shown, tools)
    if talk.failure:
        tried = execution.Attempt("", UNANSWERED, talk.failure)
    else:
        tried = execution.attempt(
            setting.file, talk.reply, case.rows, case.sort, options.deadline
        )
    return tried, talk.spent, talk.steps


def solve(
    setting: Setting,
    pairs: Sequence[tuple[str, str]],
    models: Models,
    store: shelves.Shelves,
    options: Options,
    tell: Callable[[Trial], None],
) -> list[Trial]:
    """Asks every question of one database variant through each arm.

    Args:
        setting: The database variant.
        pairs: Each arm with the history condition it runs under.
        models: The model, as a writer and as a speaker.
        store: Where bundles are built.
        options: What to run.
        tell: Called with each trial as it is ruled on.

    Returns:
        One trial per question, arm and condition.
    """
    trials = []
    for arm, mode in pairs:
        for case in setting.cases:
            shelf = None
            if arm in shelves.ARMS or arm == AGENT:
                records = harness.subset(mode, setting.history, case.overlap)
                read = records if arm in MINES else ()
                built = shelves.HARNESS if arm == AGENT else arm
                shelf = store.shelf(setting.file, built, read)
            trial = ask(setting, case, (arm, mode), shelf, models, options)
            tell(trial)
            trials.append(trial)
    return trials


def ignore(trial: Trial) -> None:
    """Takes no notice of a trial; the default for run's tell.

    Args:
        trial: The trial.
    """
    del trial


def run(
    source: corpora.Corpus,
    writer: seams.Writer,
    options: Options,
    folder: pathlib.Path,
    tell: Callable[[Trial], None] = ignore,
    speak: speakers.Speak | None = None,
) -> Result:
    """Asks a model every sound held-out question of a corpus.

    Args:
        source: The corpus.
        writer: The model, best wrapped in a Memo.
        options: What to run.
        folder: A working folder for bundles and renamed copies.
        tell: Called with each trial as it is ruled on, to show
            progress.
        speak: The same model, taking the agent arm's turns with
            tools, best wrapped in an agent.Cached; only the agent
            arm needs it.

    Returns:
        The result.

    Raises:
        groundwork.core.errors.Invalid: The corpus is malformed, a
            database is missing or cannot be renamed, an arm or
            condition is unknown, or the agent arm has no speaker.
    """
    unknown = sorted(
        set(options.arms) - set(ARMS) | set(options.modes) - set(harness.MODES)
    )
    if unknown:
        raise errors.Invalid(f"unknown arms or conditions: {unknown}")
    if AGENT in options.arms and speak is None:
        raise errors.Invalid("the agent arm needs a model that takes tools")
    harness.check(
        harness.Options(
            schema=options.schema,
            decoys=options.decoys,
            scale=options.scale,
            budgets=(options.budget,),
        )
    )
    models = Models(writer, speak)
    store = shelves.Shelves(folder / "shelves")
    pairs = runs(options.arms, options.modes)
    again = [pair for pair in pairs if pair[0] in RENAMES]
    trials: list[Trial] = []
    dropped: list[tuple[str, str, str]] = []
    noisy = 0
    for database in options.databases or source.databases():
        scene = harness.stage(source, database)
        noisy += len(scene.noisy)
        setting = original(scene, options)
        setting = decoyed(setting, folder / "decoys" / database, options)
        trials += solve(setting, pairs, models, store, options, tell)
        if options.renamed and again:
            copy, left = renamed(
                setting, folder / "renamed" / database, options
            )
            dropped += left
            trials += solve(copy, again, models, store, options, tell)
    return Result(
        options=options,
        model=writer.name,
        trials=tuple(trials),
        noisy=noisy,
        unrenamed=tuple(dropped),
        failures=store.reported(),
        skipped=store.skipped(),
    )

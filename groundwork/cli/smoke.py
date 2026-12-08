# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Smoke: a few held-out questions asked of the served product.

The solve command asks a model for SQL directly; this asks the
product as a user would reach it. One corpus database is built into
a bundle, exactly as the bridge arm builds it, and served by the real
MCP server on 127.0.0.1 through the self-test's stage, with the
database as its only source. The configured agent model then answers
each question in a fresh conversation through the ADK agent arm,
calling the server's tools as it chooses.

Each conversation is read like any product answer, and scored like
a solve trial: the rows of the last query the agent ran are compared
with the gold rows. It also counts what went wrong on the way: the
questions where no tool was called, the tool calls that failed, the
conversations whose last tool call failed, and the conversations that
broke off with an error, such as a tool call the model wrote that
could not be parsed.

For example:

    >>> from groundwork.cli import smoke
    >>> from groundwork.evaluation.arms import agent
    >>> call = agent.Call("query", {"statement": "SELECT 1"},
    ...                   {"error": "no such column"})
    >>> smoke.ended(agent.Transcript("Sorry.", (call,)))
    True
"""

import dataclasses
import json
import pathlib
from collections.abc import Mapping, Sequence

from groundwork.cli import selftest
from groundwork.core import errors
from groundwork.core import values
from groundwork.credentials import service
from groundwork.evaluation import grounding
from groundwork.evaluation.arms import agent
from groundwork.evaluation.bridge import corpus as corpora
from groundwork.evaluation.bridge import execution
from groundwork.evaluation.bridge import harness
from groundwork.evaluation.bridge import shelves
from groundwork.evaluation.bridge import solving
from groundwork.settings import config
from groundwork.sources import sqlite

LIMIT = 20
ROWS = 10_000
CALLER = values.Principal("smoke@groundwork.local", human=False)
NOQUERY = "noquery"
QUERY = "query"
BROKEN = "broken"
JSON = "smoke.json"
MODES = (harness.NONE, harness.FULL)


@dataclasses.dataclass(frozen=True, slots=True)
class Probe:
    """One question asked of the served product.

    Attributes:
        name: The question's id.
        question: Its words.
        tools: The name of each tool the agent called, in order.
        failed: How many of those calls failed.
        ended: True when the conversation's last tool call failed.
        outcome: "correct" or "wrong" by the rows of the last query
            the agent ran; "noquery" when it ran none; "broken" when
            the conversation broke off with an error.
        stated: True when the gold is one row and the reply states
            every number in it.
        statement: The last query the agent ran, if any.
        text: The agent's final reply, or the error.
    """

    name: str
    question: str
    tools: tuple[str, ...]
    failed: int
    ended: bool
    outcome: str
    stated: bool = False
    statement: str = ""
    text: str = ""


def ended(transcript: agent.Transcript) -> bool:
    """Reports whether a conversation's last tool call failed.

    Args:
        transcript: The conversation.

    Returns:
        True when there was a tool call and the last one failed.
    """
    return bool(transcript.calls) and transcript.calls[-1].failed()


def said(gold: execution.Rows, text: str) -> bool:
    """Reports whether a reply states every number of a one-row gold.

    A number counts as stated when the reply holds it within the
    execution tolerance, or rounded to two places.

    Args:
        gold: The gold rows.
        text: The agent's final reply.

    Returns:
        True when the gold is one row holding at least one number,
        and the reply states each of them.
    """
    if len(gold) != 1:
        return False
    wanted = [
        float(cell)
        for cell in gold[0]
        if isinstance(cell, (int, float)) and not isinstance(cell, bool)
    ]
    found = grounding.numbers(text)
    return bool(wanted) and all(
        any(
            execution.equal(number, given) or round(number, 2) == given
            for given in found
        )
        for number in wanted
    )


def rule(transcript: agent.Transcript, case: solving.Case) -> Probe:
    """Scores one conversation against its question's gold rows.

    Args:
        transcript: The conversation.
        case: The question.

    Returns:
        The probe.
    """
    record = case.settled.record
    outcome = NOQUERY
    statement = ""
    queried = [
        call
        for call in transcript.calls
        if call.name == QUERY and not call.failed()
    ]
    if queried:
        last = agent.receipt(queried[-1])
        statement = last.statement
        same = execution.match(case.rows, last.rows, case.sort)
        outcome = execution.CORRECT if same else execution.WRONG
    return Probe(
        name=record.name,
        question=record.question,
        tools=tuple(call.name for call in transcript.calls),
        failed=sum(1 for call in transcript.calls if call.failed()),
        ended=ended(transcript),
        outcome=outcome,
        stated=said(case.rows, transcript.text),
        statement=statement,
        text=transcript.text,
    )


def unsigned(**named: object) -> tuple[None, None]:
    """Finds no Google credentials, for a source that needs none.

    A SQLite file is read under the file's own permissions, so the
    service mode's credentials are never Google's here, and the run
    needs no Google sign-in on the machine.

    Args:
        **named: The scopes asked for; ignored.

    Returns:
        No credentials and no project.
    """
    del named
    return None, None


def staged(
    settings: config.Config, root: pathlib.Path, file: pathlib.Path
) -> selftest.Stage:
    """Prepares a stage that serves one bundle over one database.

    Args:
        settings: The configuration; its models are kept.
        root: The bundle's folder.
        file: The database file; its name is the source's.

    Returns:
        The stage, not yet entered, in service mode with no Google
        credentials and room for the largest gold result.
    """
    chosen = settings.model_copy(
        update={
            "bundle": config.Bundle(path=str(root)),
            "access": config.Access(mode="service"),
            "server": settings.server.model_copy(
                update={
                    "expose": True,
                    "limits": config.Limits(rows=ROWS),
                }
            ),
        }
    )
    sources = {file.stem: sqlite.Sqlite(file.stem, file)}
    return selftest.Stage(chosen, sources, service.Service(unsigned))


def run(
    source: corpora.Corpus,
    database: str,
    settings: config.Config,
    subject: agent.Agent,
    folder: pathlib.Path,
    shape: tuple[str, int] = (harness.FULL, LIMIT),
) -> list[Probe]:
    """Asks the served product a database's first sound questions.

    Args:
        source: The corpus.
        database: The database.
        settings: The configuration; its models are kept.
        subject: The agent, whose converse holds one conversation.
        folder: Where the bundle is built.
        shape: The history condition the bundle is built under,
            "none" or "full", and how many questions to ask.

    Returns:
        One probe per question.

    Raises:
        groundwork.core.errors.Invalid: The corpus is malformed, the
            database is missing, or the condition is not none or full.
        groundwork.core.errors.Error: A local server did not start.
    """
    mode, limit = shape
    if mode not in MODES:
        raise errors.Invalid(
            f"the smoke run builds under none or full: {mode}"
        )
    scene = harness.stage(source, database)
    setting = solving.original(scene, solving.Options(limit=limit))
    records = scene.history if mode == harness.FULL else ()
    shelf = shelves.Shelves(folder).shelf(scene.file, shelves.BRIDGE, records)
    probes = []
    with staged(settings, shelf.root, scene.file) as stage:
        address = stage.endpoint(CALLER)
        key = selftest.token(CALLER)
        for case in setting.cases:
            record = case.settled.record
            try:
                talk = subject.converse(record.question, None, address, key)
            except errors.Error as failure:
                broke = Probe(
                    record.name, record.question, (), 0, False, BROKEN
                )
                probes.append(dataclasses.replace(broke, text=str(failure)))
                continue
            probes.append(rule(talk, case))
    return probes


def summarize(probes: Sequence[Probe]) -> dict[str, object]:
    """Counts what a smoke run found.

    Args:
        probes: The probes.

    Returns:
        The counts: questions, those with a tool call, tool calls,
        failed calls, conversations that ended in a failed call,
        replies that state the gold, and each outcome, broken
        conversations among them.
    """
    outcomes = (execution.CORRECT, execution.WRONG, NOQUERY, BROKEN)
    return {
        "questions": len(probes),
        "tooled": sum(1 for probe in probes if probe.tools),
        "calls": sum(len(probe.tools) for probe in probes),
        "failed": sum(probe.failed for probe in probes),
        "ended": sum(1 for probe in probes if probe.ended),
        "stated": sum(1 for probe in probes if probe.stated),
        **{
            outcome: sum(1 for probe in probes if probe.outcome == outcome)
            for outcome in outcomes
        },
    }


def write(
    probes: Sequence[Probe], folder: pathlib.Path, about: Mapping[str, object]
) -> pathlib.Path:
    """Saves a smoke run as smoke.json.

    Args:
        probes: The probes.
        folder: The folder; made when missing.
        about: What was run, such as the model and the database.

    Returns:
        The file.
    """
    folder.mkdir(parents=True, exist_ok=True)
    saved = folder / JSON
    content = {
        **about,
        "summary": summarize(probes),
        "probes": [dataclasses.asdict(probe) for probe in probes],
    }
    saved.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    return saved


def sentence(probes: Sequence[Probe]) -> str:
    """Writes what a smoke run found as one sentence, for people.

    Args:
        probes: The probes.

    Returns:
        The counts summarize gives, in words.
    """
    found = summarize(probes)
    questions, tooled, calls, failed = (
        found[key] for key in ("questions", "tooled", "calls", "failed")
    )
    closed, broken, correct, stated = (
        found[key] for key in ("ended", "broken", "correct", "stated")
    )
    return (
        f"{questions} questions: {tooled} called a tool, {calls} calls,"
        f" {failed} failed; {closed} ended in a failed call, {broken}"
        f" broke off; {correct} correct by rows, {stated} stated the"
        " gold"
    )


def lines(probes: Sequence[Probe]) -> list[str]:
    """Writes one line per probe, for people.

    Args:
        probes: The probes.

    Returns:
        One line per probe: its id, outcome, tools and failed calls.
    """
    found = []
    for probe in probes:
        called = ",".join(probe.tools) or "-"
        found.append(
            f"  {probe.name}: {probe.outcome}; tools {called};"
            f" {probe.failed} failed"
        )
    return found

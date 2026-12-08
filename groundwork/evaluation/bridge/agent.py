# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Agent: the solving model drives retrieval's steps itself.

The other arms hand the model notes gathered before it reads the
question. The agent arm hands it the schema, the question and
retrieval's steps as tools (see retrieval.steps): search, concept,
expand, values, joins and check. The model calls them in its own
order, reads what each answers, and ends with its SQL. It is the
external harness, measured: the same steps the server serves to an
outside agent, driven by the model that writes the query.

The loop is held to what binds every arm:

* the same budget: every tool's answer is charged, its tokens counted
  as every arm counts them, and no answer may take more than what is
  left; once too little is left, or the model has made STEPS calls,
  no tool is offered and the model is told to write its query;
* the same bundle: the tools read the very bundle the bridge arm
  builds under the history condition, and the values each column of
  the database holds; nothing derived from a held-out question's SQL
  or hint reaches them;
* the same failures: a model that fails or runs past its deadline,
  or a tool whose source or transport fails, ends the conversation
  as a failed trial, never the run, with the kind of error. A tool
  that refuses, such as for a concept that does not exist or
  arguments it does not take, answers the model with its reason, as
  the server's tools do. Any other exception is a bug in the code,
  not the model's failure, and stops the run.

Under the "found" schema (see outline) the model starts with no
schema: each tool's answer is followed by the CREATE TABLE lines of
the tables and columns it names for the first time, and those lines
are charged with the answer, so the agent pays for its schema as
every arm does.

Every call is recorded in the trace: the tool, its arguments, the
tokens charged, whether it was refused, answered with the tool's
reason, or skipped, never run because it came past the step cap or
the budget, and the text the model was handed back. The trace thus
holds every word the tools showed the model. Cached keeps
each of the model's turns in a memo, keyed on the whole conversation
and the tools offered, so a rerun asks the model only what it has
not answered.

Typical use:

    tools = agent.Tools.over(shelf, file)
    talk = agent.Agent(speaker, budget=2000).talk(question, schema, tools)
    talk.reply, talk.spent, talk.steps
"""

import dataclasses
import inspect
import json
import pathlib
from collections.abc import Sequence

from groundwork.build import model as models
from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.bridge import context
from groundwork.evaluation.bridge import memo as memos
from groundwork.evaluation.bridge import outline
from groundwork.evaluation.bridge import shelves
from groundwork.evaluation.bridge import speaker as speakers
from groundwork.retrieval import checker as checkers
from groundwork.retrieval import harness as harnesses
from groundwork.retrieval import notes
from groundwork.retrieval import steps as stepping
from groundwork.sources import sqlite

AGENT = "agent"
STEPS = 8
FLOOR = 8
GIVEN = 200
REFUSED = "refused"
SKIPPED = "skipped"
DECLINED = "not run: the step cap or the budget is spent"
CLOSED = "No more tool calls: reply with the SQLite query now."
GUIDE = (
    "Tools: search finds the notes on tables, columns and terms whose"
    " words match; concept reads one note, briefly or in full; expand"
    " follows a note's links; values finds the columns that hold a"
    " value the question names; joins finds the join path between"
    " tables; check compiles a query without running it. Every tool's"
    " answer counts against a budget of {budget} tokens and states what"
    " it took; you may make at most {steps} calls."
)
FINISH = (
    "When you have read enough, reply with the SQLite query only, in"
    " one ```sql fenced block, with no explanation."
)


@dataclasses.dataclass(frozen=True, slots=True)
class Step:
    """One tool call, as the trace records it.

    Attributes:
        name: The tool the model called.
        given: Its arguments, as compact JSON, cut to GIVEN
            characters.
        tokens: The tokens its answer was charged.
        note: "" when it answered; REFUSED when the tool refused
            it and answered the model with its reason, such as for
            a concept that does not exist or arguments it does not
            take; SKIPPED when it was never run, past the step cap
            or the budget.
        text: What the model was handed back: the tool's answer or
            refusal, as charged; DECLINED for a call skipped while
            tools were offered; "" for one made when none were.
    """

    name: str
    given: str
    tokens: int = 0
    note: str = ""
    text: str = ""


@dataclasses.dataclass(frozen=True, slots=True)
class Talk:
    """What one conversation produced.

    Attributes:
        reply: The model's last text.
        steps: Each tool call, in order.
        spent: The tokens the tools' answers were charged.
        failure: Why the conversation broke off, for people: the
            model failed or a tool broke; "" when it ended with a
            reply.
    """

    reply: str
    steps: tuple[Step, ...] = ()
    spent: int = 0
    failure: str = ""


def given(call: speakers.Call) -> str:
    """Writes a call's arguments for the trace.

    Args:
        call: The call.

    Returns:
        The arguments as sorted, compact JSON, at most GIVEN
        characters.
    """
    text = json.dumps(
        dict(call.arguments),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return text[:GIVEN]


def describe(tool: speakers.Function) -> dict[str, str]:
    """Names what a model is told of one tool.

    Args:
        tool: The tool.

    Returns:
        Its name, its signature and its docstring.
    """
    return {
        "name": tool.__name__,
        "signature": str(inspect.signature(tool)),
        "doc": inspect.getdoc(tool) or "",
    }


class Tools:
    """Retrieval's steps as the tools the solving model calls.

    Every method a model calls takes plain arguments and answers with
    text whose last line states its tokens; the docstrings are what
    the model is told of each tool.

    Attributes:
        steps: Retrieval's steps over the arm's bundle and database.
        checker: Compiles queries against the database, reading no
            row.
        left: The most tokens the next answer may take.
    """

    def __init__(
        self, steps: stepping.Steps, checker: checkers.Checker
    ) -> None:
        """Binds the tools to the steps and the database.

        Args:
            steps: Retrieval's steps over the bundle.
            checker: Compiles queries against the database.
        """
        self.steps = steps
        self.checker = checker
        self.left = stepping.LIMIT

    @classmethod
    def over(cls, shelf: shelves.Shelf, file: pathlib.Path) -> "Tools":
        """Readies the tools over an arm's bundle and its database.

        Args:
            shelf: The bundle the bridge arm built.
            file: The database file the query runs on.

        Returns:
            The tools.
        """
        loop = shelf.harness or harnesses.Harness(
            shelf.concepts.values(), shelf.assets, None, shelf.search
        )
        source = sqlite.Sqlite(file.stem, file)
        return cls(stepping.Steps(loop), checkers.Checker(source))

    def functions(self) -> tuple[speakers.Function, ...]:
        """Lists the tools, as the model is offered them.

        Returns:
            search, concept, expand, values, joins and check.
        """
        return (
            self.search,
            self.concept,
            self.expand,
            self.values,
            self.joins,
            self.check,
        )

    def run(self, call: speakers.Call, left: int) -> tuple[str, bool]:
        """Runs one call within what is left of the budget.

        Args:
            call: The call.
            left: The tokens left; the answer takes no more.

        Returns:
            The answer, and True when the tool refused: an unknown
            tool, arguments it does not take, or a reason of its own,
            such as a concept that does not exist.

        Raises:
            Exception: The tool raised anything but a groundwork
                error, which is a bug, not a refusal.
        """
        self.left = min(left, stepping.LIMIT)
        chosen = {tool.__name__: tool for tool in self.functions()}.get(
            call.name
        )
        if chosen is None:
            refusal = f"error: no tool named {call.name!r}"
            return stepping.bound("error", [refusal], self.left).text, True
        arguments = dict(call.arguments)
        if isinstance(arguments.get("tables"), str):
            arguments["tables"] = [arguments["tables"]]
        try:
            inspect.signature(chosen).bind(**arguments)
        except TypeError as failure:
            return self.refuse(call.name, failure), True
        try:
            return chosen(**arguments), False
        except errors.Error as failure:
            return self.refuse(call.name, failure), True

    def refuse(self, name: str, failure: Exception) -> str:
        """Writes a tool's refusal, as its answer to the model.

        Args:
            name: The tool.
            failure: Why it refused.

        Returns:
            The excerpt that gives the reason, within what is left.
        """
        return stepping.bound(name, [f"error: {failure}"], self.left).text

    def search(self, query: str) -> str:
        """Finds the notes whose words best match a query.

        Args:
            query: Words to look for, such as a phrase of the
                question.

        Returns:
            One line per note found, best first: tables, definitions
            of business terms and other concepts by their ID, then
            the columns whose names or descriptions share the
            query's words.
        """
        return self.steps.search(query, limit=self.left).text

    def concept(self, path: str, full: bool = False) -> str:
        """Reads one note by its ID, or a table's by its name.

        Args:
            path: The note's ID, as search lists it; or a table's
                name, or "<table>.<column>" for that column alone.
            full: True for the whole note; else a brief: a table's
                columns, one line each, or a term's definition and
                its SQL.

        Returns:
            The note's text.
        """
        return self.steps.concept(path, full=full, limit=self.left).text

    def expand(self, path: str) -> str:
        """Follows one note's links to the notes it reaches.

        Args:
            path: The note's ID.

        Returns:
            One line per note reached: the tables a term reads, the
            tables a table joins, then its alternatives.
        """
        return self.steps.expand(path, limit=self.left).text

    def joins(self, tables: list[str]) -> str:
        """Finds the shortest join path that connects some tables.

        Args:
            tables: The tables' names, the most wanted first.

        Returns:
            The tables the path passes through and the key columns
            of each join; a table no join reaches is named.
        """
        names = [str(name) for name in tables]
        return self.steps.joins(names, limit=self.left).text

    def check(self, sql: str) -> str:
        """Compiles a SQLite query without running it.

        Args:
            sql: The query.

        Returns:
            "compiles", or why not and the names it does not know.
        """
        return stepping.check(self.checker, sql, limit=self.left).text

    def values(self, text: str) -> str:
        """Finds the columns that hold a value the text names.

        Args:
            text: The question, or a phrase that names a value such
                as a place, a status or a code.

        Returns:
            One line per value found: the words, the column that
            holds them, and whether the data dictionary lists them
            or the database holds them.
        """
        return self.steps.values(text, limit=self.left).text


class Cached:
    """A speaker whose turns are kept in a memo.

    Each turn is keyed on the whole conversation before it and the
    tools offered, so a rerun replays a conversation from disk and
    asks the model only past where it was last answered.

    Attributes:
        speak: The model's speaker.
        memo: Where the turns are kept.
    """

    def __init__(self, speak: speakers.Speak, memo: memos.Memo) -> None:
        """Puts a memo in front of a speaker.

        Args:
            speak: The model's speaker.
            memo: Where the turns are kept; its model is the
                speaker's.
        """
        self.speak = speak
        self.memo = memo

    def __call__(
        self,
        turns: Sequence[speakers.Turn],
        tools: Sequence[speakers.Function],
    ) -> speakers.Turn:
        """Takes the model's turn, from the memo when it is kept.

        Args:
            turns: The conversation so far.
            tools: The tools the model may call.

        Returns:
            The model's turn.

        Raises:
            groundwork.core.errors.Error: The model failed; nothing
                is kept.
        """
        content = {
            "turns": [speakers.encode(turn) for turn in turns],
            "tools": [describe(tool) for tool in tools],
        }

        def ask() -> str:
            """Asks the model for its turn.

            Returns:
                The turn, as JSON.
            """
            return json.dumps(speakers.encode(self.speak(turns, tools)))

        text = self.memo.recall(content, ask)
        try:
            return speakers.decode(json.loads(text))
        except ValueError as failure:
            raise errors.Error(
                f"a kept turn is unreadable: {failure}"
            ) from failure


class Agent:
    """Holds the solving model's conversations through the tools.

    Attributes:
        speak: Takes the model's turns.
        budget: The tokens every conversation's tool answers share.
        cap: The most tool calls one conversation may make.
        assets: The database's tables, when the schema is shown only
            as the tools reach it; None when it is shown whole.
    """

    def __init__(
        self,
        speak: speakers.Speak,
        budget: int = context.BUDGET,
        cap: int = STEPS,
        assets: Sequence[values.Asset] | None = None,
    ) -> None:
        """Readies the conversations.

        Args:
            speak: Takes the model's turns.
            budget: The tokens the tool answers share.
            cap: The most tool calls one conversation may make.
            assets: The database's tables, to show the schema as the
                tools reach it; None to show it whole up front.
        """
        self.speak = speak
        self.budget = budget
        self.cap = cap
        self.assets = assets

    def opening(self, question: str, schema: str) -> str:
        """Writes the user's message that opens a conversation.

        Args:
            question: The question's words.
            schema: The database's schema, as every arm shows it.

        Returns:
            The instruction, the schema, the tools and their limits,
            the question and how to end.
        """
        guide = GUIDE.format(budget=self.budget, steps=self.cap)
        parts = [context.INSTRUCTION]
        if schema:
            parts.append(f"Schema:\n{schema}")
        parts += [guide, f"Question: {question}", FINISH]
        return "\n\n".join(parts)

    def extend(self, text: str, seen: set[str], left: int) -> str:
        """Follows a tool's answer with the schema it reached anew.

        Args:
            text: The answer.
            seen: What the conversation reached before; what the
                answer adds is added when it is shown.
            left: The tokens left; the answer and its schema take no
                more.

        Returns:
            The answer, then "Schema:" and the CREATE TABLE lines of
            the tables and columns it names for the first time, when
            there are any and they fit; else the answer as it is.
        """
        if self.assets is None:
            return text
        reached = outline.named(text, self.assets)
        grown = outline.grown(self.assets, seen, reached)
        extended = f"{text}\nSchema:\n{grown}"
        if not grown or notes.size(extended) > left:
            return text
        seen.update(reached)
        return extended

    def open(self, spent: int, steps: Sequence[Step]) -> bool:
        """Reports whether the model may still call a tool.

        Args:
            spent: The tokens charged so far.
            steps: The calls made so far.

        Returns:
            True while fewer than cap calls were made and at least
            FLOOR tokens are left.
        """
        return len(steps) < self.cap and self.budget - spent >= FLOOR

    def talk(self, question: str, schema: str, tools: Tools) -> Talk:
        """Holds one conversation until the model writes its query.

        Args:
            question: The question's words.
            schema: The schema shown up front; "" when it is shown
                only as the tools reach it.
            tools: The tools over the arm's bundle and database.

        Returns:
            The model's last text, each call, the tokens charged, and
            why the conversation broke off when it did.

        Raises:
            Exception: A tool raised what is neither a groundwork
                error nor a source's or transport's failure: a bug,
                raised as it is.
        """
        turns = [speakers.Turn(speakers.USER, self.opening(question, schema))]
        trace: list[Step] = []
        seen: set[str] = set()
        spent = 0
        offered = self.open(spent, trace)
        while True:
            try:
                move = self.speak(turns, tools.functions() if offered else ())
            except errors.Error as failure:
                return Talk("", tuple(trace), spent, f"model: {failure}")
            turns.append(move)
            if not move.calls or not offered:
                trace += [
                    Step(call.name, given(call), 0, SKIPPED)
                    for call in move.calls
                ]
                return Talk(move.text, tuple(trace), spent)
            for call in move.calls:
                if not self.open(spent, trace):
                    skipped = Step(
                        call.name, given(call), 0, SKIPPED, DECLINED
                    )
                    trace.append(skipped)
                    turns.append(
                        speakers.Turn(speakers.TOOL, DECLINED, name=call.name)
                    )
                    continue
                try:
                    text, refused = tools.run(call, self.budget - spent)
                # A source or transport that fails ends this trial
                # alone; anything else is a bug and stops the run.
                # pylint: disable-next=broad-exception-caught
                except Exception as failure:
                    if not models.external(failure):
                        raise
                    kind = type(failure).__name__
                    broke = f"tool {call.name}: {kind}: {failure}"
                    return Talk("", tuple(trace), spent, broke)
                text = self.extend(text, seen, self.budget - spent)
                tokens = notes.size(text)
                spent += tokens
                note = REFUSED if refused else ""
                trace.append(Step(call.name, given(call), tokens, note, text))
                turns.append(
                    speakers.Turn(speakers.TOOL, text, name=call.name)
                )
            offered = self.open(spent, trace)
            if not offered:
                last = turns[-1]
                turns[-1] = dataclasses.replace(
                    last, text=f"{last.text}\n{CLOSED}"
                )

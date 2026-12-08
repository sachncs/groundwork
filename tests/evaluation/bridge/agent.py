# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the solving model driving retrieval's steps, scripted.

No model is called. A Script plays the model: it answers each turn
from a list of moves, or from a rule over what it has read, and
keeps every turn it was shown, so a test can see what reached it.
"""

import dataclasses
import pathlib
import re
import tempfile
from collections.abc import Iterator, Mapping, Sequence

import pytest

from groundwork.core import errors
from groundwork.evaluation.bridge import agent
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import harness
from groundwork.evaluation.bridge import haystack
from groundwork.evaluation.bridge import memo
from groundwork.evaluation.bridge import novelty
from groundwork.evaluation.bridge import shelves
from groundwork.evaluation.bridge import speaker
from groundwork.retrieval import notes
from tests.evaluation import bridge

SQL = "```sql\nSELECT MAX(placed) FROM orders WHERE state = 'O'\n```"
QUESTION = "When was the latest open order placed?"


def calls(*pairs: tuple[str, dict[str, object]]) -> speaker.Turn:
    """Writes a model's turn that calls tools.

    Args:
        *pairs: Each tool's name and arguments.

    Returns:
        The turn.
    """
    return speaker.Turn(
        speaker.MODEL,
        calls=tuple(speaker.Call(name, given) for name, given in pairs),
    )


def reply(text: str) -> speaker.Turn:
    """Writes a model's turn that answers in text.

    Args:
        text: The answer.

    Returns:
        The turn.
    """
    return speaker.Turn(speaker.MODEL, text)


class Script:
    """A stand-in model that plays set moves.

    Attributes:
        name: The model's name.
        moves: The turns it plays, in order, the last one again once
            they run out.
        seen: Each conversation it was shown, with the tools offered.
    """

    name = "ollama/scripted"

    def __init__(self, *moves: speaker.Turn) -> None:
        """Readies the moves.

        Args:
            *moves: The turns to play.
        """
        self.moves = list(moves)
        self.seen: list[tuple[list[speaker.Turn], list[str]]] = []

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Writes nothing: the script only takes turns.

        Args:
            prompt: Ignored.
            schema: Ignored.

        Returns:
            An empty reply.
        """
        del prompt, schema
        return ""

    def __call__(
        self,
        turns: Sequence[speaker.Turn],
        tools: Sequence[speaker.Function],
    ) -> speaker.Turn:
        """Plays the next move.

        Args:
            turns: The conversation so far.
            tools: The tools offered.

        Returns:
            The next move.

        Raises:
            groundwork.core.errors.Error: The move is a failure.
        """
        self.seen.append((list(turns), [tool.__name__ for tool in tools]))
        move = self.moves[min(len(self.seen), len(self.moves)) - 1]
        if move.role == "fail":
            raise errors.Error(move.text)
        return move


@pytest.fixture(name="shop")
def fixture() -> Iterator[tuple[shelves.Shelf, pathlib.Path]]:
    """Builds the bridge arm's bundle of the tiny shop, from history.

    Yields:
        The shelf and the database file.
    """
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        scene = harness.stage(found, "shop")
        store = shelves.Shelves(folder / "shelves")
        shelf = store.shelf(scene.file, shelves.HARNESS, scene.history)
        yield shelf, scene.file


def test_talk(shop: tuple[shelves.Shelf, pathlib.Path]) -> None:
    """The model calls each step, every answer charged, then answers.

    Args:
        shop: The bundle and the database.
    """
    shelf, file = shop
    script = Script(
        calls(
            ("search", {"query": "open order"}),
            ("values", {"text": "orders from the North"}),
        ),
        calls(
            ("concept", {"path": "bigquery/orders"}),
            ("expand", {"path": "bigquery/orders"}),
            ("joins", {"tables": "orders"}),
            ("check", {"sql": "SELECT placed FROM orders"}),
        ),
        reply(SQL),
    )
    talk = agent.Agent(script, budget=2000).talk(
        QUESTION,
        "CREATE TABLE orders (id INTEGER);",
        agent.Tools.over(shelf, file),
    )
    assert talk.reply == SQL and not talk.failure
    names = [step.name for step in talk.steps]
    assert names == ["search", "values", "concept", "expand", "joins", "check"]
    assert all(not step.note for step in talk.steps)
    assert talk.spent == sum(step.tokens for step in talk.steps) <= 2000
    opening = script.seen[0][0][0].text
    assert "budget of 2000 tokens" in opening and "at most 8 calls" in opening
    assert QUESTION in opening and "CREATE TABLE orders" in opening
    assert script.seen[0][1] == [
        "search",
        "concept",
        "expand",
        "values",
        "joins",
        "check",
    ]
    answers = [turn for turn in script.seen[-1][0] if turn.role == "tool"]
    assert len(answers) == len(talk.steps)
    for answer, step in zip(answers, talk.steps):
        assert answer.text.endswith(f"[{step.name}: {step.tokens} tokens]")
        assert notes.size(answer.text) == step.tokens
        assert step.text == answer.text
    assert "'North' -> customers.region (database)" in answers[1].text
    assert answers[-1].text.startswith("compiles")
    assert talk.steps[4].given == '{"tables":"orders"}'
    bare = dataclasses.replace(shelf, harness=None)
    assert agent.Tools.over(bare, file).search("orders").startswith("- ")


def test_budget(shop: tuple[shelves.Shelf, pathlib.Path]) -> None:
    """No answer runs past the budget; once spent, no tool is offered.

    Args:
        shop: The bundle and the database.
    """
    shelf, file = shop
    script = Script(
        calls(("search", {"query": QUESTION}), ("values", {"text": QUESTION})),
        reply(SQL),
    )
    talk = agent.Agent(script, budget=20).talk(
        QUESTION, "", agent.Tools.over(shelf, file)
    )
    assert talk.spent <= 20
    assert [step.note for step in talk.steps] == ["", agent.SKIPPED]
    assert notes.size(talk.steps[0].text) == talk.steps[0].tokens > 0
    assert talk.steps[1].text == agent.DECLINED
    last = script.seen[-1]
    assert last[1] == []
    assert last[0][-1].text == f"{agent.DECLINED}\n{agent.CLOSED}"


def test_grown(shop: tuple[shelves.Shelf, pathlib.Path]) -> None:
    """Under "found" each answer brings the schema it reached, charged.

    Args:
        shop: The bundle and the database.
    """
    shelf, file = shop
    script = Script(
        calls(
            ("concept", {"path": "bigquery/orders"}),
            ("concept", {"path": "bigquery/orders"}),
            ("search", {"query": "customers region"}),
        ),
        reply(SQL),
    )
    talker = agent.Agent(script, budget=400, assets=shelf.assets)
    talk = talker.talk(QUESTION, "", agent.Tools.over(shelf, file))
    assert "Schema:" not in script.seen[0][0][0].text
    first, again, third = talk.steps
    assert "\nSchema:\nCREATE TABLE orders (" in first.text
    assert "PRIMARY KEY (id)" in first.text
    assert "Schema:" not in again.text
    assert "Schema:\nCREATE TABLE customers (" in third.text
    assert talk.spent == sum(step.tokens for step in talk.steps) <= 400
    for step in talk.steps:
        assert notes.size(step.text) == step.tokens
    tight = agent.Agent(Script(*script.moves), budget=30, assets=shelf.assets)
    short = tight.talk(QUESTION, "", agent.Tools.over(shelf, file))
    assert short.spent <= 30
    assert talker.extend("nothing here", set(), 100) == "nothing here"
    whole = agent.Agent(script, budget=400)
    assert whole.extend("orders", set(), 100) == "orders"


def test_cap(shop: tuple[shelves.Shelf, pathlib.Path]) -> None:
    """Past the step cap a call is skipped, and so is one unasked for.

    Args:
        shop: The bundle and the database.
    """
    shelf, file = shop
    searching = calls(("search", {"query": "orders"}))
    script = Script(searching, searching, searching)
    talk = agent.Agent(script, cap=2).talk(
        QUESTION, "", agent.Tools.over(shelf, file)
    )
    assert [step.note for step in talk.steps] == ["", "", agent.SKIPPED]
    assert all(step.text.startswith("- ") for step in talk.steps[:2])
    assert talk.steps[2].text == ""
    assert talk.reply == "" and not talk.failure
    assert script.seen[-1][1] == []
    assert script.seen[-1][0][-1].text.endswith(agent.CLOSED)


def test_refusals(shop: tuple[shelves.Shelf, pathlib.Path]) -> None:
    """A tool that refuses answers the model with its reason.

    Args:
        shop: The bundle and the database.
    """
    shelf, file = shop
    script = Script(
        calls(
            ("concept", {"path": "shop/ghosts"}),
            ("search", {"words": "x"}),
            ("guess", {}),
        ),
        reply(SQL),
    )
    talk = agent.Agent(script).talk(
        QUESTION, "", agent.Tools.over(shelf, file)
    )
    assert [step.note for step in talk.steps] == [agent.REFUSED] * 3
    answers = [turn.text for turn in script.seen[-1][0] if turn.role == "tool"]
    assert [step.text for step in talk.steps] == answers
    assert [step.tokens for step in talk.steps] == [
        notes.size(answer) for answer in answers
    ]
    assert "concept 'shop/ghosts' not found" in answers[0]
    assert "missing a required argument: 'query'" in answers[1]
    assert "no tool named 'guess'" in answers[2]
    assert talk.reply == SQL


class Brittle(agent.Tools):
    """Tools whose search loses its connection."""

    def search(self, query: str) -> str:
        """Fails the way a transport does.

        Args:
            query: Ignored.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError(f"index lost for {query}")


class Buggy(agent.Tools):
    """Tools whose search has a bug."""

    def search(self, query: str) -> str:
        """Breaks the way code with a bug does.

        Args:
            query: Ignored.

        Raises:
            TypeError: Always.
        """
        raise TypeError(f"bad index for {query}")


def test_failures(shop: tuple[shelves.Shelf, pathlib.Path]) -> None:
    """A failing model or transport ends the talk; a bug is raised.

    Args:
        shop: The bundle and the database.
    """
    shelf, file = shop
    down = Script(speaker.Turn("fail", "the model is down"))
    talk = agent.Agent(down).talk(QUESTION, "", agent.Tools.over(shelf, file))
    assert talk.failure == "model: the model is down"
    tools = agent.Tools.over(shelf, file)
    brittle = Brittle(tools.steps, tools.checker)
    script = Script(
        calls(("values", {"text": QUESTION}), ("search", {"query": "x"}))
    )
    broke = agent.Agent(script).talk(QUESTION, "", brittle)
    assert broke.failure == "tool search: ConnectionError: index lost for x"
    assert [step.name for step in broke.steps] == ["values"]
    assert broke.spent == broke.steps[0].tokens
    buggy = Buggy(tools.steps, tools.checker)
    again = Script(calls(("search", {"query": "x"})))
    with pytest.raises(TypeError, match="bad index"):
        agent.Agent(again).talk(QUESTION, "", buggy)


def test_cached(shop: tuple[shelves.Shelf, pathlib.Path]) -> None:
    """A rerun replays the talk from the memo and asks nothing.

    Args:
        shop: The bundle and the database.
    """
    shelf, file = shop
    with tempfile.TemporaryDirectory() as root:
        moves = (calls(("search", {"query": "open order"})), reply(SQL))
        first = Script(*moves)
        kept = memo.Memo(first, pathlib.Path(root), {"temperature": 0.0})
        one = agent.Agent(agent.Cached(first, kept)).talk(
            QUESTION, "", agent.Tools.over(shelf, file)
        )
        second = Script(*moves)
        again = memo.Memo(second, pathlib.Path(root), {"temperature": 0.0})
        two = agent.Agent(agent.Cached(second, again)).talk(
            QUESTION, "", agent.Tools.over(shelf, file)
        )
        assert one == two and not second.seen
        assert again.hits == 2 and not again.misses
        other = agent.Agent(agent.Cached(second, again)).talk(
            "Another question?", "", agent.Tools.over(shelf, file)
        )
        assert other.steps and len(second.seen) == 2
    with tempfile.TemporaryDirectory() as root:
        lone = Script(reply(SQL))
        store = memo.Memo(lone, pathlib.Path(root), {})
        cached = agent.Cached(lone, store)
        opening = [speaker.Turn(speaker.USER, QUESTION)]
        assert cached(opening, []).text == SQL
        held = next(store.root.rglob("*.json"))
        held.write_text(
            '{"model": "ollama/scripted", "reply": "not json"}',
            encoding="utf-8",
        )
        with pytest.raises(errors.Error, match="unreadable"):
            cached(opening, [])


class Reader:
    """A stand-in model that reads every note search names, in full.

    Attributes:
        name: The model's name.
        seen: The text of every turn it was shown.
    """

    name = "ollama/reader"

    def __init__(self) -> None:
        """Starts having seen nothing."""
        self.seen: list[str] = []

    def __call__(
        self,
        turns: Sequence[speaker.Turn],
        tools: Sequence[speaker.Function],
    ) -> speaker.Turn:
        """Searches, then reads and expands every note found.

        Args:
            turns: The conversation so far.
            tools: The tools offered.

        Returns:
            The next move: the searches, the reads, then a query.
        """
        self.seen += [turn.text for turn in turns]
        question = turns[0].text.split("Question: ")[1].split("\n")[0]
        answered = [turn for turn in turns if turn.role == speaker.TOOL]
        if tools and not answered:
            return calls(
                ("search", {"query": question}),
                ("values", {"text": question}),
                ("joins", {"tables": ["orders", "customers"]}),
            )
        if tools and len(answered) == 3:
            paths = re.findall(r"^- (\S+) \(", answered[0].text, re.M)
            return calls(
                *[("concept", {"path": path, "full": True}) for path in paths],
                *[("expand", {"path": path}) for path in paths],
            )
        return reply("SELECT 1")


def gathered(
    scene: harness.Scene,
    store: shelves.Shelves,
    leak: bool = False,
    found: bool = False,
) -> tuple[str, str]:
    """Has the reader talk through every held-out question, ablated.

    Args:
        scene: The shop, its gold settled.
        store: Where bundles are built.
        leak: True to hand every build t5's revealed SQL and hint as
            history, as a broken build path would.
        found: True to show the schema only as the tools reach it.

    Returns:
        The text of every turn the reader was shown, and the text of
        every step of each trace: the tool, its arguments, its note
        and the text it handed back.
    """
    reader = Reader()
    traced: list[str] = []
    for settled in scene.sound + scene.noisy:
        overlap = scene.overlaps.get(settled.record.name, novelty.Overlap())
        records = harness.subset(harness.ABLATED, scene.history, overlap)
        if leak:
            records += tuple(
                dataclasses.replace(entry.record, split=corpus.HISTORY)
                for entry in scene.sound
                if entry.record.name == "t5"
            )
        shelf = store.shelf(scene.file, shelves.HARNESS, records)
        assets = shelf.assets if found else None
        talker = agent.Agent(reader, 100_000, 60, assets)
        tools = agent.Tools.over(shelf, scene.file)
        talk = talker.talk(settled.record.question, "", tools)
        traced += [
            f"{step.name} {step.given} {step.note} {step.text}"
            for step in talk.steps
        ]
    return "\n".join(reader.seen), "\n".join(traced)


def test_sealed() -> None:
    """No held-out SQL or hint reaches the agent arm under ablation.

    The scorer reveals every held-out question first, as a run does.
    The reader then searches, reads every note it finds in full and
    follows every link, over the very bundle the bridge arm builds
    without the question's near past queries. The marker held-out
    SQL and hints carry appears in nothing it was shown and in no
    step of any trace, whose text is what the tools handed back;
    handed to a build as history, it would, and the trace alone
    would show it.
    """
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        scene = harness.stage(found, "shop")
        seen, traced = gathered(scene, shelves.Shelves(folder / "shelves"))
        assert "[concept:" in traced
        text = f"{seen}\n{traced}"
        assert bridge.CANARY not in text
        for entry in scene.sound + scene.noisy:
            assert entry.record.sql not in text
            if entry.record.evidence:
                assert entry.record.evidence not in text
        _, leaked = gathered(scene, shelves.Shelves(folder / "leaked"), True)
        assert bridge.CANARY in leaked


def test_unseen() -> None:
    """Among decoys, the schema the agent reaches carries no hint.

    The same reader talks over a decoy copy of the shop, shown the
    schema only as its tools reach it: the marker held-out SQL and
    hints carry, and that SQL and those hints verbatim, appear in
    nothing it was shown, schema lines included.
    """
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        scene = harness.stage(found, "shop")
        copy = haystack.inject(
            scene.file, folder / "copy", haystack.SYNONYM, 3, seed=7
        )
        moved = dataclasses.replace(scene, file=copy.file)
        seen, traced = gathered(
            moved, shelves.Shelves(folder / "shelves"), found=True
        )
        assert "Schema:\nCREATE TABLE" in traced
        text = f"{seen}\n{traced}"
        assert bridge.CANARY not in text
        for entry in scene.sound + scene.noisy:
            assert entry.record.sql not in text
            if entry.record.evidence:
                assert entry.record.evidence not in text

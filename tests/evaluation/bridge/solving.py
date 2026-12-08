# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: a model writing SQL for each held-out question, per arm."""

import collections
import dataclasses
import pathlib
import tempfile
from collections.abc import Iterator, Mapping, Sequence

import pytest

from groundwork.build import model as models
from groundwork.core import errors
from groundwork.evaluation.bridge import context
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import harness
from groundwork.evaluation.bridge import haystack
from groundwork.evaluation.bridge import memo
from groundwork.evaluation.bridge import novelty
from groundwork.evaluation.bridge import outline
from groundwork.evaluation.bridge import scoring
from groundwork.evaluation.bridge import shelves
from groundwork.evaluation.bridge import solving
from groundwork.evaluation.bridge import speaker
from tests.build import model as fakes
from tests.evaluation import bridge
from tests.evaluation.bridge import agent as agents

SPENT = (
    "SELECT SUM(o.amount) FROM orders AS o JOIN customers AS c"
    " ON o.customer = c.id WHERE c.status = 1"
)
LATEST = "SELECT MAX(placed) FROM orders WHERE state = 'O'"


class Solver:
    """A stand-in model that answers well only when told the term.

    Attributes:
        name: The model's name.
        prompts: Every prompt it was asked, in order.
    """

    name = "ollama/solver"

    def __init__(self) -> None:
        """Creates the solver with no prompts seen."""
        self.prompts: list[str] = []

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Writes SQL for the question at the end of a prompt.

        Args:
            prompt: The prompt.
            schema: Ignored.

        Returns:
            The right query for the spending question only when the
            notes say what active means; a fixed query for the open
            orders question; a broken query otherwise.

        Raises:
            groundwork.core.errors.Error: The question names every
                customer, which this model cannot bear.
        """
        del schema
        self.prompts.append(prompt)
        if "every customer" in prompt:
            raise errors.Error("the model is down")
        if "spent by active" in prompt:
            notes = prompt.split("Question:")[0]
            if "status = 1" in notes:
                return f"```sql\n{SPENT}\n```"
            return "SELECT SUM(amount) FROM orders"
        if "open order" in prompt:
            return LATEST
        return "SELECT nope"


@pytest.fixture(name="folder")
def fixture() -> Iterator[pathlib.Path]:
    """Writes the tiny shop corpus in a fresh folder.

    Yields:
        A folder holding the corpus under "corpus", with room for
        bundles and copies beside it.
    """
    with tempfile.TemporaryDirectory() as root:
        bridge.make(pathlib.Path(root) / "corpus")
        yield pathlib.Path(root)


def outcomes(result: solving.Result) -> dict[tuple[str, ...], str]:
    """Indexes a result's outcomes.

    Args:
        result: The result.

    Returns:
        Each trial's outcome by question, arm, condition and variant.
    """
    return {
        (trial.name, trial.arm, trial.mode, trial.variant): trial.outcome
        for trial in result.trials
    }


def test_run(folder: pathlib.Path) -> None:
    """Every arm asks every sound question, once per condition.

    Args:
        folder: The corpus and room for bundles.
    """
    source = corpus.Corpus(folder / "corpus")
    model = Solver()
    told: list[solving.Trial] = []
    result = solving.run(
        source,
        model,
        solving.Options(renamed=True),
        folder / "work",
        told.append,
    )
    assert result.model == "ollama/solver"
    assert result.noisy == 2
    assert not result.unrenamed
    assert len(result.trials) == len(told) == 3 * 9 + 3 * 7
    found = outcomes(result)
    assert found[("t1", "bridge", "full", "original")] == "correct"
    assert found[("t1", "bridge", "none", "original")] == "correct"
    assert found[("t1", "evidence", "none", "original")] == "correct"
    assert found[("t1", "table", "none", "original")] == "wrong"
    assert found[("t1", "bare", "none", "original")] == "wrong"
    assert found[("t2", "bare", "none", "original")] == "correct"
    assert found[("t2", "bare", "none", "renamed")] == "error"
    assert found[("t1", "bridge", "full", "renamed")] == "error"
    failed = [trial for trial in result.trials if trial.name == "t5"]
    assert {trial.outcome for trial in failed} == {solving.UNANSWERED}
    assert all(trial.unanswered() for trial in failed)
    assert all(trial.detail.startswith("model:") for trial in failed)
    assert not any(trial.unanswered() for trial in result.trials[:1])
    arms = collections.Counter(trial.arm for trial in result.trials)
    assert arms == {
        "bridge": 18,
        "harness": 18,
        "table": 3,
        "evidence": 3,
        "bare": 6,
    }
    renamed = [trial for trial in result.trials if trial.variant == "renamed"]
    assert {trial.arm for trial in renamed} == {"bare", "bridge", "harness"}
    assert found[("t1", "harness", "full", "original")] == "correct"
    for prompt in model.prompts:
        if "Notes:" in prompt and bridge.CANARY in prompt:
            assert "means nothing" in prompt
    schemas = [
        prompt.split("Schema:")[1].split("Question:")[0].split("Notes:")[0]
        for prompt in model.prompts
    ]
    shown = [text for text in schemas if "TABLE t1" in text]
    assert shown and not any("customers" in text for text in shown)


def test_novelty(folder: pathlib.Path) -> None:
    """Only a bundle built from a near past query makes a trial near.

    Args:
        folder: The corpus and room for bundles.
    """
    source = corpus.Corpus(folder / "corpus")
    result = solving.run(
        source, Solver(), solving.Options(databases=("shop",)), folder / "w"
    )
    for trial in result.trials:
        if trial.arm not in solving.MINES or trial.mode != harness.FULL:
            assert trial.novelty == harness.NOVEL
        if trial.mode == harness.FULL and trial.intrinsic == harness.NEAR:
            assert trial.novelty == harness.NEAR
    assert any(trial.intrinsic == harness.NEAR for trial in result.trials)


def test_resume(folder: pathlib.Path) -> None:
    """A rerun through a memo asks the model nothing new.

    Args:
        folder: The corpus and room for bundles.
    """
    source = corpus.Corpus(folder / "corpus")
    model = Solver()
    options = solving.Options(
        arms=(context.BARE,), limit=1, budget=50, deadline=5.0
    )
    first = memo.Memo(model, folder / "cache", {"temperature": 0.0})
    one = solving.run(source, first, options, folder / "w")
    assert len(one.trials) == 1
    asked = len(model.prompts)
    second = memo.Memo(model, folder / "cache", {"temperature": 0.0})
    two = solving.run(source, second, options, folder / "w")
    assert len(model.prompts) == asked
    assert second.hits == 1 and not second.misses
    assert one.trials == two.trials


def test_unrenamed(folder: pathlib.Path) -> None:
    """A gold the rewrite changes is left out of the renamed runs.

    Args:
        folder: The corpus and room for bundles.
    """
    source = corpus.Corpus(folder / "corpus")
    scene = harness.stage(source, "shop")
    setting = solving.original(scene, solving.Options())
    case = setting.cases[0]
    odd = (
        solving.Case(
            case.settled,
            "SELECT 1 FROM nowhere",
            case.rows,
            False,
            case.overlap,
        ),
        solving.Case(case.settled, case.sql, ((0,),), case.sort, case.overlap),
    )
    bent = solving.Setting(
        setting.database,
        setting.variant,
        setting.file,
        setting.schema,
        setting.history
        + (corpus.Record("hx", "shop", "?", sql="SELECT nope FROM orders"),),
        odd,
    )
    copy, dropped = solving.renamed(bent, folder / "r", solving.Options())
    assert not copy.cases
    assert len(copy.history) == len(setting.history)
    assert [reason for _, _, reason in dropped][1] == "other rows"
    assert "nowhere" in dropped[0][2]


def test_invalid(folder: pathlib.Path) -> None:
    """Unknown arms or conditions are refused before anything runs.

    Args:
        folder: The corpus and room for bundles.
    """
    source = corpus.Corpus(folder / "corpus")
    for options in (
        solving.Options(arms=("oracle",)),
        solving.Options(modes=("some",)),
    ):
        with pytest.raises(errors.Invalid, match="unknown"):
            solving.run(source, Solver(), options, folder / "w")
    solving.ignore(
        solving.Trial("d", "q", "bare", "none", "original", "", "", "", "", "")
    )


def test_unanswered(folder: pathlib.Path) -> None:
    """A provider that fails on every question never stops the run.

    Args:
        folder: The corpus and room for bundles.
    """
    source = corpus.Corpus(folder / "corpus")
    broken = models.Adk(fakes.modules(kind=fakes.Broken).__getitem__)
    writer = models.Model("gemini-x", runner=broken)
    options = solving.Options(arms=(context.BARE, context.TABLE))
    result = solving.run(source, writer, options, folder / "w")
    assert len(result.trials) == 2 * 3
    assert all(trial.unanswered() for trial in result.trials)
    assert all("connection refused" in trial.detail for trial in result.trials)


def test_retrieval(
    folder: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retrieval that fails on a question leaves only it unanswered.

    Args:
        folder: The corpus and room for bundles.
        monkeypatch: Breaks retrieval for one question.
    """
    shown = context.retrieved

    def retrieved(
        arm: str, question: str, shelf: shelves.Shelf, budget: int
    ) -> list[str]:
        """Retrieves as context does, but fails on the open orders.

        Args:
            arm: The retrieving arm.
            question: The question's words.
            shelf: The bundle.
            budget: The token budget.

        Returns:
            The notes context retrieves.

        Raises:
            groundwork.core.errors.Invalid: The question asks about
                open orders.
        """
        if "open order" in question:
            raise errors.Invalid("the bundle is broken")
        return shown(arm, question, shelf, budget)

    monkeypatch.setattr(context, "retrieved", retrieved)
    source = corpus.Corpus(folder / "corpus")
    options = solving.Options(arms=(context.HARNESS,), modes=("none",))
    result = solving.run(source, Solver(), options, folder / "w")
    failed = [
        trial
        for trial in result.trials
        if trial.detail.startswith("retrieval:")
    ]
    assert len(failed) == 1 < len(result.trials)
    assert failed[0].unanswered()
    assert failed[0].detail == "retrieval: the bundle is broken"
    assert failed[0].spent == 0


class Killed(BaseException):
    """The run was stopped from outside, as by an interrupt."""


class Fragile(Solver):
    """A solver whose run is killed after a number of replies.

    Attributes:
        left: How many more replies it writes before the run dies.
    """

    def __init__(self, left: int) -> None:
        """Creates the solver.

        Args:
            left: How many replies it writes before the run dies.
        """
        super().__init__()
        self.left = left

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Writes like the solver until the run is killed.

        Args:
            prompt: The prompt.
            schema: Ignored.

        Returns:
            What the solver writes.

        Raises:
            Killed: Its replies are spent.
        """
        if not self.left:
            raise Killed()
        self.left -= 1
        return super().write(prompt, schema)


def test_killed(folder: pathlib.Path) -> None:
    """A killed run, started again, asks only what it had not kept.

    The rerun builds its bundles in a new folder, as a rerun of the
    command does, so the prompts must not depend on where they are.

    Args:
        folder: The corpus and room for bundles.
    """
    source = corpus.Corpus(folder / "corpus")
    options = solving.Options(renamed=True)
    clean = Solver()
    whole = memo.Memo(clean, folder / "whole", {})
    solving.run(source, whole, options, folder / "clean")
    fragile = Fragile(7)
    first = memo.Memo(fragile, folder / "cache", {})
    with pytest.raises(Killed):
        solving.run(source, first, options, folder / "first")
    kept = [text for text in fragile.prompts if "every customer" not in text]
    again = Solver()
    second = memo.Memo(again, folder / "cache", {})
    solving.run(source, second, options, folder / "second")
    assert 0 < len(kept) == first.misses < whole.misses
    assert sorted(again.prompts + kept) == sorted(clean.prompts)
    assert second.misses == whole.misses - first.misses


class Explorer:
    """A stand-in model that searches first, then answers as Solver.

    Attributes:
        name: The model's name.
        seen: The text of every turn it was shown.
    """

    name = "ollama/solver"

    def __init__(self) -> None:
        """Starts having seen nothing."""
        self.seen: list[str] = []

    def __call__(
        self,
        turns: Sequence[speaker.Turn],
        tools: Sequence[speaker.Function],
    ) -> speaker.Turn:
        """Calls search and values once, then writes a query.

        Args:
            turns: The conversation so far.
            tools: The tools offered.

        Returns:
            The calls, then the right query for the spending question
            only when the tools said what active means, a fixed one
            for the open orders question, a broken one otherwise.

        Raises:
            groundwork.core.errors.Error: The question names every
                customer, which this model cannot bear.
        """
        self.seen += [turn.text for turn in turns]
        question = turns[0].text.split("Question: ")[1].split("\n")[0]
        if "every customer" in question:
            raise errors.Error("the model is down")
        answered = [turn.text for turn in turns if turn.role == speaker.TOOL]
        if tools and not answered:
            return speaker.Turn(
                speaker.MODEL,
                calls=(
                    speaker.Call("search", {"query": question}),
                    speaker.Call("values", {"text": question}),
                ),
            )
        if "spent by active" in question:
            if "status = 1" in "\n".join(answered):
                return speaker.Turn(speaker.MODEL, f"```sql\n{SPENT}\n```")
            return speaker.Turn(
                speaker.MODEL, "SELECT SUM(amount) FROM orders"
            )
        if "open order" in question:
            return speaker.Turn(speaker.MODEL, LATEST)
        return speaker.Turn(speaker.MODEL, "SELECT nope")


def test_agent(folder: pathlib.Path) -> None:
    """The agent arm talks through each question once per condition.

    Args:
        folder: The corpus and room for bundles.
    """
    source = corpus.Corpus(folder / "corpus")
    options = solving.Options(arms=(solving.AGENT,), budget=300, steps=4)
    with pytest.raises(errors.Invalid, match="takes tools"):
        solving.run(source, Solver(), options, folder / "w")
    explorer = Explorer()
    result = solving.run(
        source, Solver(), options, folder / "w", speak=explorer
    )
    assert len(result.trials) == 3 * 3
    assert {trial.arm for trial in result.trials} == {"agent"}
    found = outcomes(result)
    for mode in harness.MODES:
        assert found[("t2", "agent", mode, "original")] == "correct"
        assert found[("t5", "agent", mode, "original")] == "unanswered"
    for trial in result.trials:
        if trial.name == "t5":
            assert trial.detail == "model: the model is down"
            assert not trial.trace
            continue
        assert [step.name for step in trial.trace] == ["search", "values"]
        assert 0 < trial.spent == sum(step.tokens for step in trial.trace)
        assert trial.spent <= 300
    assert bridge.CANARY not in "\n".join(explorer.seen)
    setting = solving.original(harness.stage(source, "shop"), options)
    with pytest.raises(errors.Invalid, match="bundle and a speaker"):
        solving.converse(
            setting, setting.cases[0], None, solving.Models(Solver()), options
        )


def probed(source: corpus.Corpus, folder: pathlib.Path) -> str:
    """Has the reader drive the agent arm through a whole run, ablated.

    Args:
        source: The corpus.
        folder: Room for bundles.

    Returns:
        The text of every turn the reader was shown, of every step
        of each trace with the text it handed back, and of each
        trial's detail.
    """
    reader = agents.Reader()
    options = solving.Options(
        arms=(solving.AGENT,),
        modes=(harness.ABLATED,),
        budget=100_000,
        steps=60,
    )
    result = solving.run(source, Solver(), options, folder / "w", speak=reader)
    assert {trial.mode for trial in result.trials} == {harness.ABLATED}
    traced = [
        f"{step.name} {step.given} {step.note} {step.text}"
        for trial in result.trials
        for step in trial.trace
    ]
    return "\n".join(
        reader.seen + traced + [trial.detail for trial in result.trials]
    )


def test_sealed(folder: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No held-out SQL or hint reaches the agent arm under ablation.

    A whole run asks the agent arm every question, as solve does,
    from the bundle built without the question's near past queries.
    The reader searches, reads every note it finds in full and
    follows every link. The marker that held-out SQL and hints carry
    appears in no turn it was shown and in no step of any trace, and
    neither does any held-out SQL or hint; handed to a build as
    history, the marker would.

    Args:
        folder: The corpus and room for bundles.
        monkeypatch: Hands every build a held-out question, last.
    """
    source = corpus.Corpus(folder / "corpus")
    revealed = scoring.held(source, "shop")
    shown = probed(source, folder / "sealed")
    assert "[concept:" in shown and "concept {" in shown
    assert bridge.CANARY not in shown
    for record in revealed:
        assert record.sql not in shown
        if record.evidence:
            assert record.evidence not in shown
    (leaked,) = [
        dataclasses.replace(record, split=corpus.HISTORY)
        for record in revealed
        if bridge.CANARY in record.sql
    ]
    subset = harness.subset

    def leaking(
        mode: str,
        history: Sequence[corpus.Record],
        overlap: novelty.Overlap,
    ) -> tuple[corpus.Record, ...]:
        """Picks the history as a run does, then adds the leak.

        Args:
            mode: The condition.
            history: The past questions.
            overlap: The question's overlap with them.

        Returns:
            The history the condition reads, and the leaked question.
        """
        return (*subset(mode, history, overlap), leaked)

    monkeypatch.setattr(harness, "subset", leaking)
    assert bridge.CANARY in probed(source, folder / "leaked")


def test_found(folder: pathlib.Path) -> None:
    """Among decoys, each arm shows only the schema it reached.

    Every arm's notes and schema share the budget; the evidence and
    bare arms reach no table and show none. The gold rows read on
    the original are the rows the copy returns.

    Args:
        folder: The corpus and room for bundles and copies.
    """
    source = corpus.Corpus(folder / "corpus")
    model = Solver()
    options = solving.Options(
        modes=(harness.ABLATED,),
        budget=120,
        schema=outline.FOUND,
        decoys=haystack.SYNONYM,
        scale=2,
    )
    result = solving.run(source, model, options, folder / "work")
    assert all(trial.spent <= 120 for trial in result.trials)
    found = outcomes(result)
    assert found[("t2", "bare", "none", "original")] == "correct"
    reaching = [trial for trial in result.trials if trial.arm in shelves.ARMS]
    drawn = [prompt for prompt in model.prompts if "Schema:" in prompt]
    assert 0 < len(drawn) <= len(reaching)
    for prompt in drawn:
        schema = prompt.split("Schema:\n")[1].split("\n\nNotes:")[0]
        assert all(
            line.startswith("CREATE TABLE") for line in schema.splitlines()
        )
    retrieved = [
        trial
        for trial in result.trials
        if trial.arm in shelves.ARMS and trial.spent
    ]
    assert retrieved
    whole = solving.run(
        source,
        Solver(),
        dataclasses.replace(options, schema=outline.FULL),
        folder / "whole",
    )
    assert outcomes(whole)[("t2", "bare", "none", "original")] == "correct"
    copy = folder / "whole" / "decoys" / "shop" / "shop.sqlite"
    assert len(solving.schema(copy).splitlines()) > 9 * 3
    with pytest.raises(errors.Invalid):
        solving.run(
            source,
            model,
            dataclasses.replace(options, schema="some"),
            folder / "bad",
        )

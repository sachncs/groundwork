# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: execution accuracy written as JSON and Markdown."""

import dataclasses
import json
import pathlib
import tempfile

from groundwork.evaluation.bridge import accuracy
from groundwork.evaluation.bridge import agent
from groundwork.evaluation.bridge import determinism
from groundwork.evaluation.bridge import report
from groundwork.evaluation.bridge import solving

COUNT = 12


def trial(
    place: int, arm: str, mode: str, outcome: str, variant: str = "original"
) -> solving.Trial:
    """Builds one trial of question q<place> of database d.

    Args:
        place: The question's number; the first half are novel.
        arm: The arm.
        mode: The history condition.
        outcome: The outcome.
        variant: "original" or "renamed".

    Returns:
        The trial.
    """
    own = "novel" if place < COUNT // 2 else "near"
    return solving.Trial(
        database="d",
        name=f"q{place}",
        arm=arm,
        mode=mode,
        variant=variant,
        novelty=own if mode == "full" else "novel",
        intrinsic=own,
        shape="filter" if place % 2 else "join",
        difficulty="simple",
        outcome=outcome,
        spent=10 * place,
        sql="SELECT 1",
    )


def ruled(place: int) -> str:
    """Rules the table arm: four right, the last unanswered.

    Args:
        place: The question's number.

    Returns:
        The outcome.
    """
    if place < 4:
        return "correct"
    return "unanswered" if place == COUNT - 1 else "wrong"


def result() -> solving.Result:
    """Builds a result where the bridge arm wins and the copy drops.

    Returns:
        The result.
    """
    trials = []
    for place in range(COUNT):
        trials += [
            trial(place, "bridge", "full", "correct"),
            trial(place, "bridge", "none", "correct"),
            trial(place, "table", "none", ruled(place)),
            trial(
                place,
                "evidence",
                "none",
                "correct" if place < COUNT - 1 else "timeout",
            ),
            trial(place, "bare", "none", "error"),
            trial(place, "bare", "none", "error", "renamed"),
            trial(
                place,
                "bridge",
                "none",
                "correct" if place % 2 else "wrong",
                "renamed",
            ),
        ]
    return solving.Result(
        options=solving.Options(modes=("none", "full"), renamed=True),
        model="ollama/solver",
        trials=tuple(trials),
        noisy=2,
        unrenamed=(("d", "q99", "other rows"),),
        failures=("build x: y",),
        skipped=("d t.c: Timeout: slow",),
    )


def find(rows: object, **wanted: object) -> dict[str, object]:
    """Finds the one row whose fields hold the wanted values.

    Args:
        rows: The rows.
        **wanted: The fields and values to match.

    Returns:
        The row.
    """
    assert isinstance(rows, list)
    found: list[dict[str, object]] = [
        row
        for row in rows
        if all(row.get(key) == value for key, value in wanted.items())
    ]
    assert len(found) == 1, found
    return found[0]


def test_accuracy() -> None:
    """Every arm's accuracy is tallied with its outcomes."""
    summary = accuracy.summarize(result())
    assert summary["questions"] == {
        "asked": COUNT,
        "novel": COUNT // 2,
        "near": COUNT // 2,
        "noisy": 2,
        "unrenamed": 1,
    }
    assert summary["skipped"] == {
        "count": 1,
        "columns": ["d t.c: Timeout: slow"],
    }
    rows = summary["accuracy"]
    full = find(rows, arm="bridge", mode="full", group="all")
    assert full["accuracy"] == 1.0 and full["count"] == COUNT
    assert full["built"] == {"count": COUNT // 2, "accuracy": 1.0}
    novel = find(rows, arm="table", mode="none", group="novel")
    assert novel["accuracy"] == round(4 / 6, 4)
    whole = find(rows, arm="table", mode="none", group="all")
    assert (whole["wrong"], whole["unanswered"]) == (COUNT - 5, 1)
    ceiling = find(rows, arm="evidence (ceiling)", mode="none", group="all")
    assert (ceiling["correct"], ceiling["timeout"]) == (COUNT - 1, 1)
    bare = find(rows, variant="renamed", arm="bare", group="all")
    assert bare["error"] == COUNT and bare["accuracy"] == 0.0
    strata = find(
        summary["strata"],
        arm="table",
        dimension="shape",
        value="join",
    )
    assert strata["count"] == COUNT // 2


def test_comparisons() -> None:
    """The bridge arm is paired with the table and bare arms."""
    summary = accuracy.summarize(result())
    table = find(
        summary["comparisons"],
        first="bridge full",
        second="table",
        group="all",
    )
    assert table["count"] == COUNT
    assert table["effect"] == round(8 / 12, 4)
    assert table["verdict"] == "win"
    near = find(
        summary["comparisons"],
        first="bridge none",
        second="bare",
        group="near",
    )
    assert near["count"] == COUNT // 2
    assert near["verdict"] == "underpowered"


def test_agent() -> None:
    """The agent arm is paired with the arms that share its bundle."""
    step = agent.Step("search", '{"query":"x"}', 7, text="- orders (table)")
    agents = tuple(
        dataclasses.replace(
            trial(place, "agent", "full", "wrong" if place else "correct"),
            trace=(step,),
        )
        for place in range(COUNT)
    )
    whole = result()
    found = dataclasses.replace(whole, trials=whole.trials + agents)
    summary = accuracy.summarize(found)
    rival = find(
        summary["comparisons"],
        first="agent full",
        second="bridge full",
        group="all",
    )
    assert rival["count"] == COUNT and rival["verdict"] == "loss"
    assert (
        find(
            summary["comparisons"],
            first="agent full",
            second="table",
            group="all",
        )["count"]
        == COUNT
    )
    rows = summary["comparisons"]
    assert isinstance(rows, list)
    assert not [row for row in rows if row["second"] == "harness full"]
    traced = find(summary["trials"], arm="agent", id="q0")
    assert traced["trace"] == [
        {
            "tool": "search",
            "given": '{"query":"x"}',
            "tokens": 7,
            "note": "",
            "text": "- orders (table)",
        }
    ]
    options = summary["options"]
    assert isinstance(options, dict) and options["steps"] == agent.STEPS


def test_gaps() -> None:
    """The share of the gap to the ceiling is measured per group."""
    summary = accuracy.summarize(result())
    gap = find(summary["gaps"], mode="full", group="all")
    assert gap["count"] == COUNT
    assert gap["closed"] == round((1 - 4 / 12) / (11 / 12 - 4 / 12), 4)
    assert accuracy.closed(0.5, 0.5, 0.4) is None
    alone = solving.Result(
        options=solving.Options(),
        model="m",
        trials=tuple(trial(0, "bridge", "none", "correct") for _ in range(1)),
    )
    assert not accuracy.summarize(alone)["gaps"]


def test_drops() -> None:
    """The renamed drop is paired by question, original minus copy."""
    summary = accuracy.summarize(result())
    drop = find(summary["drops"], arm="bridge", mode="none", group="all")
    assert (drop["original"], drop["renamed"]) == (1.0, 0.5)
    assert drop["effect"] == 0.5 and drop["count"] == COUNT
    bare = find(summary["drops"], arm="bare", group="all")
    assert bare["effect"] == 0.0


def test_write() -> None:
    """Both files are written; the ceiling is labelled as one."""
    with tempfile.TemporaryDirectory() as root:
        saved, text = accuracy.write(result(), pathlib.Path(root) / "out")
        loaded = json.loads(saved.read_text(encoding="utf-8"))
        written = text.read_text(encoding="utf-8")
    assert loaded["model"] == "ollama/solver"
    assert len(loaded["trials"]) == COUNT * 7
    assert loaded["unrenamed"][0]["reason"] == "other rows"
    assert "evidence (ceiling)" in written
    for title in ("Accuracy", "Comparisons", "Gap", "Renamed drop", "stratum"):
        assert title in written
    assert "12 sound held-out questions" in written
    assert report.cell(None) in written
    assert loaded["determinism"] is None
    assert "Determinism" not in written


def test_determinism() -> None:
    """A determinism check is written when it ran."""
    found = determinism.Determinism(asked=4, identical=2, failed=1)
    checked = dataclasses.replace(result(), repeated=found)
    summary = accuracy.summarize(checked)
    assert summary["determinism"] == {
        "asked": 4,
        "identical": 2,
        "failed": 1,
        "fraction": 0.6667,
    }
    written = accuracy.render(summary)
    assert "## Determinism" in written
    assert "2 of 4 sampled prompts" in written
    assert "(0.667 of those answered); 1 failed" in written

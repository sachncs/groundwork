# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: writing a bridge evaluation as JSON and Markdown."""

import json
import pathlib
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import harness
from groundwork.evaluation.bridge import report
from groundwork.evaluation.bridge import scoring
from tests.evaluation import bridge


@pytest.fixture(name="result", scope="module")
def fixture() -> Iterator[harness.Result]:
    """Runs the shop corpus with a small haystack and the replay.

    Yields:
        The result.
    """
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        yield harness.run(
            found,
            harness.Options(
                haystack=True, scales=(1,), replay=True, resamples=50
            ),
            folder / "work",
        )


def test_summarize(result: harness.Result) -> None:
    """Every metric is reported for all, novel and near, with counts.

    Args:
        result: The harness result.
    """
    summary = report.summarize(result)
    assert summary["questions"] == {
        "sound": 3,
        "noisy": 2,
        "novel": 1,
        "near": 2,
    }
    assert report.dig(summary, "noisy", "reasons") == {
        "empty": 1,
        "error": 1,
    }
    rows = report.listed(summary, "groups")
    assert len(rows) == 3 * 3 * 3
    full = {
        (row["arm"], row["group"]): row
        for row in rows
        if row["mode"] == "full"
    }
    assert full[("bridge", "near")]["count"] == 2
    assert full[("bridge", "novel")]["count"] == 1
    assert report.dig(full[("bridge", "all")], "evidence", "hit") == 2
    assert report.dig(full[("table", "all")], "evidence", "rate") == 0.0
    assert report.dig(full[("bridge", "all")], "evidence", "reasons") == {
        "prose": 1
    }
    assert summary["skipped"] == {"count": 0, "columns": []}
    json.dumps(summary)


def test_comparisons(result: harness.Result) -> None:
    """Arms are paired per condition, and conditions per own novelty.

    Args:
        result: The harness result.
    """
    rows = report.comparisons(result)
    arms = [row for row in rows if row["second"] == "table full"]
    assert len(arms) == 2 * (len(report.METRICS) * 3 + 4)
    assert {row["first"] for row in arms} == {"bridge full", "harness full"}
    against = [row for row in rows if row["second"] == "bridge full"]
    assert {row["first"] for row in against} == {"harness full"}
    cross = [row for row in rows if row["second"] == "harness none"]
    assert [row["group"] for row in cross][:3] == [
        "all (own)",
        "novel (own)",
        "near (own)",
    ]
    empty = [
        row
        for row in rows
        if row["second"] == "table ablated" and row["group"] == "near"
    ]
    assert all(row["count"] == 0 and row["effect"] is None for row in empty)
    assert all(row["verdict"] == "underpowered" for row in rows)


def test_extras(result: harness.Result) -> None:
    """Haystack and replay totals are kept per kind.

    Args:
        result: The harness result.
    """
    stacked = report.stacks(result)
    assert {(row["arm"], row["kind"]) for row in stacked} == {
        ("table", "synonym"),
        ("bridge", "synonym"),
        ("table", "stale"),
        ("bridge", "stale"),
        ("harness", "synonym"),
        ("harness", "stale"),
    }
    played = report.replays(result)
    kinds = {row["kind"]: row for row in report.listed(played, "kinds")}
    assert kinds["drop"]["precision"] == 1.0
    assert kinds["drop"]["spurious"] == 0
    remap = kinds["remap"]
    flagged, hits = remap["flagged"], remap["hits"]
    assert isinstance(flagged, int) and isinstance(hits, int)
    assert remap["recall"] == 1.0
    assert remap["spurious"] == flagged - hits > 0


def test_write(result: harness.Result) -> None:
    """Both files are written, and the Markdown names every section.

    Args:
        result: The harness result.
    """
    with tempfile.TemporaryDirectory() as root:
        saved, text = report.write(result, pathlib.Path(root) / "out")
        loaded = json.loads(saved.read_text(encoding="utf-8"))
        written = text.read_text(encoding="utf-8")
    assert len(loaded["trials"]) == len(result.trials)
    for heading in (
        "## Retrieval",
        "## Comparisons",
        "## Recall at five by stratum",
        "## Haystack",
        "## Change replay",
    ):
        assert heading in written
    bare = harness.Result(options=harness.Options())
    plain = report.render(report.summarize(bare))
    assert "## Haystack" not in plain and "## Change replay" not in plain


def test_helpers() -> None:
    """Numbers, cells and nested reads are safe for any value."""
    assert report.mean([]) is None
    assert report.number(None) is None
    assert report.number(float("nan")) is None
    assert report.number(1 / 3) == 0.3333
    assert report.cell(None) == "-"
    assert report.cell(0.5) == "0.500"
    assert report.cell("a|b") == "a\\|b"
    assert report.dig({"a": {"b": 1}}, "a", "b") == 1
    assert report.dig({"a": 1}, "a", "b") is None
    assert report.ratio(1, 0) is None
    hit = scoring.Score((1.0,) * 3, True, (1.0, 1.0), scoring.HIT)
    assert report.evidence(hit) == 1.0
    assert (
        report.evidence(
            scoring.Score((1.0,) * 3, True, (1.0, 1.0), scoring.UNSCORED)
        )
        is None
    )


def test_dominance(result: harness.Result) -> None:
    """Each candidate's coverage is set against the table arm's.

    Args:
        result: The harness result.
    """
    rows = report.dominance(result)
    assert len(rows) == 3 * 2 * 2
    assert {row["arm"] for row in rows} == {"bridge", "harness"}
    assert {row["budget"] for row in rows} == set(scoring.BUDGETS)
    for row in rows:
        assert row["count"] == 3
        dominated, strict = row["dominated"], row["strict"]
        assert isinstance(dominated, float) and isinstance(strict, float)
        assert 0.0 <= strict <= dominated <= 1.0
        coverage, table, effect = row["coverage"], row["table"], row["effect"]
        assert isinstance(coverage, float) and isinstance(table, float)
        assert effect == round(coverage - table, 4)
    text = report.render(report.summarize(result))
    assert "## Dominance over the table arm" in text
    assert "schema full: the whole schema, free" in text
    assert "## Decoy copies" not in text


def test_budgets() -> None:
    """Any budgets may be scored, each its own metric and column."""
    assert list(report.metrics((2000, 4000))) == [
        "recall@5",
        "cover@5",
        "budget@2000",
        "budget@4000",
        "evidence",
    ]
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        options = harness.Options(
            modes=("none",),
            resamples=50,
            budgets=(50, 400),
            schema="found",
            decoys="stale",
            scale=1,
        )
        run = harness.run(found, options, folder / "work")
        summary = report.summarize(run)
        text = report.render(summary)
    assert "| R@50 tokens | R@400 tokens |" in text
    assert "scored among stale decoys at 1x" in text
    assert "## Decoy copies" in text
    assert {row["metric"] for row in report.comparisons(run)} >= {
        "budget@50",
        "budget@400",
    }
    assert report.listed(summary, "copies")[0]["injected"] == 9

# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Report: a bridge evaluation written as JSON and as Markdown tables.

summarize turns a harness result into plain lists and mappings that
JSON can hold: every metric for every arm and history condition,
separately for all questions, the novel ones and the near ones, each
with its count; recall at five by database, difficulty, shape and
novelty; the paired comparisons, each with its count, effect, 95%
interval, minimum detectable effect and verdict; the haystack and
replay tables; the noisy questions with their reasons; and every
trial. render writes the same as Markdown, and write saves both.

The arms are compared within each history condition: bridge against
table, harness against table, and harness against bridge. The arms
that mine history are also compared across conditions, full and
ablated against none and full against ablated, grouped by each
question's own novelty, so a win that comes only from reusing a near
copy of a past query shows.

For example:

    >>> from groundwork.evaluation.bridge import report
    >>> report.mean([0.5, 1.0])
    0.75
    >>> report.number(float("inf")) is None
    True
"""

import collections
import dataclasses
import json
import math
import pathlib
from collections.abc import Callable, Iterable, Mapping, Sequence

from groundwork.evaluation.bridge import harness
from groundwork.evaluation.bridge import power
from groundwork.evaluation.bridge import replay
from groundwork.evaluation.bridge import scoring
from groundwork.evaluation.bridge import shelves

ALL = "all"
GROUPS = (ALL, harness.NOVEL, harness.NEAR)
DIMENSIONS = ("database", "difficulty", "shape", "novelty")
PRIMARY = "recall@5"
CROSS = (
    (harness.FULL, harness.NONE),
    (harness.ABLATED, harness.NONE),
    (harness.FULL, harness.ABLATED),
)
PAIRS = (
    (shelves.BRIDGE, shelves.TABLE),
    (shelves.HARNESS, shelves.TABLE),
    (shelves.HARNESS, shelves.BRIDGE),
)
JSON = "bridge.json"
MARKDOWN = "bridge.md"

Metric = Callable[[scoring.Score], float | None]


def mean(numbers: Sequence[float]) -> float | None:
    """Averages numbers.

    Args:
        numbers: The numbers.

    Returns:
        Their mean, or None when there are none.
    """
    return sum(numbers) / len(numbers) if numbers else None


def number(value: float | None) -> float | None:
    """Makes a number safe for JSON.

    Args:
        value: The number, possibly infinite.

    Returns:
        The number rounded to four places, or None when it is
        missing or infinite.
    """
    if value is None or math.isinf(value) or math.isnan(value):
        return None
    return round(value, 4)


def evidence(score: scoring.Score) -> float | None:
    """Reads evidence recovery as a pass or fail outcome.

    Args:
        score: A trial's score.

    Returns:
        One for a hit, zero for a miss, None when it was not scored.
    """
    if score.evidence == scoring.HIT:
        return 1.0
    return 0.0 if score.evidence == scoring.MISS else None


METRICS: Mapping[str, tuple[Metric, bool]] = {
    PRIMARY: (lambda score: score.recall[scoring.TOPS.index(5)], False),
    "cover@5": (lambda score: float(score.cover), True),
    "budget@1000": (lambda score: score.budget[0], False),
    "budget@2000": (lambda score: score.budget[1], False),
    "evidence": (evidence, True),
}


def grouped(trial: harness.Trial, group: str, own: bool = False) -> bool:
    """Reports whether a trial belongs to a novelty group.

    Args:
        trial: The trial.
        group: "all", "novel" or "near".
        own: True to group by the question's own novelty rather
            than the novelty against the history it was built from.

    Returns:
        True when it belongs.
    """
    label = trial.intrinsic if own else trial.novelty
    return group == ALL or label == group


def tally(trials: Sequence[harness.Trial]) -> dict[str, object]:
    """Summarizes every metric over some trials.

    Args:
        trials: The trials of one arm, condition and group.

    Returns:
        The count and each metric's mean, with evidence recovery
        broken down by outcome and the unscored by reason.
    """
    scores = [trial.score for trial in trials]
    outcomes = collections.Counter(score.evidence for score in scores)
    reasons = collections.Counter(
        score.reason for score in scores if score.evidence == scoring.UNSCORED
    )
    scored = outcomes[scoring.HIT] + outcomes[scoring.MISS]
    bridged = [score.bridged for score in scores if score.bridged is not None]
    return {
        "count": len(scores),
        "recall": {
            str(top): number(mean([score.recall[place] for score in scores]))
            for place, top in enumerate(scoring.TOPS)
        },
        "cover": number(mean([float(score.cover) for score in scores])),
        "budget": {
            str(limit): number(mean([score.budget[place] for score in scores]))
            for place, limit in enumerate(scoring.BUDGETS)
        },
        "evidence": {
            "hit": outcomes[scoring.HIT],
            "miss": outcomes[scoring.MISS],
            "unscored": outcomes[scoring.UNSCORED],
            "none": outcomes[scoring.NONE],
            "rate": number(outcomes[scoring.HIT] / scored if scored else None),
            "reasons": dict(sorted(reasons.items())),
        },
        "bridged": {"count": len(bridged), "recall": number(mean(bridged))},
    }


def runs(
    trials: Iterable[harness.Trial],
) -> dict[tuple[str, str], list[harness.Trial]]:
    """Splits trials by arm and history condition.

    Args:
        trials: The trials.

    Returns:
        The trials of each arm and condition, in order.
    """
    found: dict[tuple[str, str], list[harness.Trial]] = {}
    for trial in trials:
        found.setdefault((trial.arm, trial.mode), []).append(trial)
    return found


def groups(result: harness.Result) -> list[dict[str, object]]:
    """Summarizes every arm and condition for all, novel and near.

    Args:
        result: The harness result.

    Returns:
        One row per arm, condition and group.
    """
    rows = []
    for (arm, mode), trials in runs(result.trials).items():
        for group in GROUPS:
            chosen = [trial for trial in trials if grouped(trial, group)]
            rows.append(
                {"arm": arm, "mode": mode, "group": group} | tally(chosen)
            )
    return rows


def strata(result: harness.Result) -> list[dict[str, object]]:
    """Breaks recall at five down by database, difficulty and shape.

    Args:
        result: The harness result.

    Returns:
        One row per arm, condition, dimension and value.
    """
    rows = []
    for (arm, mode), trials in runs(result.trials).items():
        for dimension in DIMENSIONS:
            values: dict[str, list[float]] = {}
            for trial in trials:
                values.setdefault(str(getattr(trial, dimension)), []).append(
                    trial.score.recall[scoring.TOPS.index(5)]
                )
            for value, recalls in sorted(values.items()):
                rows.append(
                    {
                        "arm": arm,
                        "mode": mode,
                        "dimension": dimension,
                        "value": value,
                        "count": len(recalls),
                        "recall": number(mean(recalls)),
                    }
                )
    return rows


def pair(
    first: Sequence[harness.Trial],
    second: Sequence[harness.Trial],
    metric: str,
    seed: int,
    resamples: int,
) -> dict[str, object]:
    """Compares two runs on the questions both scored.

    Args:
        first: The first run's trials.
        second: The second run's trials.
        metric: The metric's name, from METRICS.
        seed: The resampling seed.
        resamples: How many resamples to draw.

    Returns:
        The comparison, as a JSON-ready mapping.
    """
    read, binary = METRICS[metric]
    others = {(trial.database, trial.name): trial for trial in second}
    ones: list[float] = []
    twos: list[float] = []
    for trial in first:
        other = others.get((trial.database, trial.name))
        if other is None:
            continue
        one, two = read(trial.score), read(other.score)
        if one is not None and two is not None:
            ones.append(one)
            twos.append(two)
    found = power.contrast(ones, twos, seed, resamples, binary)
    paired = found.count > 0
    return {
        "metric": metric,
        "count": found.count,
        "effect": number(found.effect) if paired else None,
        "low": number(found.low) if paired else None,
        "high": number(found.high) if paired else None,
        "detectable": number(found.detectable),
        "discordance": number(found.discordance),
        "verdict": found.verdict,
    }


def comparisons(result: harness.Result) -> list[dict[str, object]]:
    """Compares the arms within each condition, and conditions too.

    Args:
        result: The harness result.

    Returns:
        One row per comparison of PAIRS, metric and group, then
        recall at five by database, difficulty and shape against the
        table arm; then each arm that mines history across the
        conditions of CROSS.
    """
    options = result.options
    split = runs(result.trials)
    rows = []
    for mode in options.modes:
        for one, two in PAIRS:
            first = split.get((one, mode), [])
            second = split.get((two, mode), [])
            if not first or not second:
                continue
            for metric in METRICS:
                for group in GROUPS:
                    rows.append(
                        {
                            "first": f"{one} {mode}",
                            "second": f"{two} {mode}",
                            "group": group,
                        }
                        | pair(
                            [
                                trial
                                for trial in first
                                if grouped(trial, group)
                            ],
                            second,
                            metric,
                            options.seed,
                            options.resamples,
                        )
                    )
            if two == shelves.TABLE:
                rows += stratified(first, second, mode, options)
    for arm in shelves.MINES:
        for one, two in CROSS:
            first = split.get((arm, one), [])
            second = split.get((arm, two), [])
            if not first or not second:
                continue
            for group in GROUPS:
                rows.append(
                    {
                        "first": f"{arm} {one}",
                        "second": f"{arm} {two}",
                        "group": f"{group} (own)",
                    }
                    | pair(
                        [
                            trial
                            for trial in first
                            if grouped(trial, group, True)
                        ],
                        second,
                        PRIMARY,
                        options.seed,
                        options.resamples,
                    )
                )
    return rows


def stratified(
    first: Sequence[harness.Trial],
    table: Sequence[harness.Trial],
    mode: str,
    options: harness.Options,
) -> list[dict[str, object]]:
    """Compares an arm's recall at five with the table arm's by stratum.

    Args:
        first: One arm's trials under one condition.
        table: The table arm's trials under the same condition.
        mode: The condition.
        options: What was run.

    Returns:
        One row per stratum value of database, difficulty and shape.
    """
    rows = []
    name = first[0].arm
    for dimension in DIMENSIONS[:3]:
        values = sorted({str(getattr(trial, dimension)) for trial in first})
        for value in values:
            rows.append(
                {
                    "first": f"{name} {mode}",
                    "second": f"{shelves.TABLE} {mode}",
                    "group": f"{dimension} {value}",
                }
                | pair(
                    [
                        trial
                        for trial in first
                        if str(getattr(trial, dimension)) == value
                    ],
                    table,
                    PRIMARY,
                    options.seed,
                    options.resamples,
                )
            )
    return rows


def stacks(result: harness.Result) -> list[dict[str, object]]:
    """Summarizes recall at five as decoys grow, over every database.

    Args:
        result: The harness result.

    Returns:
        One row per arm, decoy kind and scale.
    """
    merged: dict[tuple[str, str, int], list[harness.Straw]] = {}
    for straw in result.straws:
        merged.setdefault((straw.arm, straw.kind, straw.scale), []).append(
            straw
        )
    return [
        {
            "arm": arm,
            "kind": kind,
            "scale": scale,
            "injected": sum(straw.injected for straw in straws),
            "real": sum(straw.real for straw in straws),
            "count": sum(len(straw.recalls) for straw in straws),
            "recall": number(
                mean([value for straw in straws for value in straw.recalls])
            ),
        }
        for (arm, kind, scale), straws in merged.items()
    ]


def ratio(part: int, whole: int) -> float | None:
    """Divides safely.

    Args:
        part: The numerator.
        whole: The denominator.

    Returns:
        The ratio, or None when the denominator is zero.
    """
    return number(part / whole) if whole else None


def replays(result: harness.Result) -> dict[str, object]:
    """Summarizes watch's precision and recall for each change kind.

    Args:
        result: The harness result.

    Returns:
        The totals per kind and every change replayed.
    """
    kinds = []
    for kind in replay.KINDS:
        chosen = [
            outcome for _, outcome in result.outcomes if outcome.kind == kind
        ]
        if not chosen:
            continue
        hits = sum(outcome.hits() for outcome in chosen)
        truth = sum(len(outcome.truth) for outcome in chosen)
        flagged = sum(len(outcome.flagged) for outcome in chosen)
        # A spurious item is flagged though its results did not change.
        kinds.append(
            {
                "kind": kind,
                "changes": len(chosen),
                "total": sum(outcome.total for outcome in chosen),
                "truth": truth,
                "flagged": flagged,
                "hits": hits,
                "spurious": flagged - hits,
                "precision": ratio(hits, flagged),
                "recall": ratio(hits, truth),
            }
        )
    return {
        "kinds": kinds,
        "changes": [
            {"database": database} | dataclasses.asdict(outcome)
            for database, outcome in result.outcomes
        ],
    }


def summarize(result: harness.Result) -> dict[str, object]:
    """Turns a harness result into what the JSON report holds.

    Args:
        result: The harness result.

    Returns:
        The summary, holding only JSON-native values.
    """
    reasons = collections.Counter(entry.noise for entry in result.noisy)
    own = collections.Counter(
        harness.NOVEL if overlap.novel() else harness.NEAR
        for overlap in result.overlaps.values()
    )
    return {
        "options": dataclasses.asdict(result.options),
        "questions": {
            "sound": len(result.overlaps),
            "noisy": len(result.noisy),
            "novel": own[harness.NOVEL],
            "near": own[harness.NEAR],
        },
        "noisy": {
            "reasons": dict(sorted(reasons.items())),
            "questions": [
                {
                    "database": entry.record.database,
                    "name": entry.record.name,
                    "noise": entry.noise,
                    "detail": entry.detail,
                }
                for entry in result.noisy
            ],
        },
        "groups": groups(result),
        "strata": strata(result),
        "comparisons": comparisons(result),
        "haystack": stacks(result),
        "replay": replays(result),
        "overlaps": [
            {
                "database": database,
                "name": name,
                "columns": number(overlap.columns),
                "shared": overlap.shared,
                "words": number(overlap.words),
                "near": list(overlap.near),
            }
            for (database, name), overlap in sorted(result.overlaps.items())
        ],
        "trials": [
            {
                key: value
                for key, value in dataclasses.asdict(trial).items()
                if key != "score"
            }
            | {"score": dataclasses.asdict(trial.score)}
            for trial in result.trials
        ],
        "failures": list(result.failures),
        "skipped": {
            "count": len(result.skipped),
            "columns": list(result.skipped),
        },
    }


def dig(found: object, *keys: str) -> object:
    """Reads a value nested in mappings.

    Args:
        found: The outer mapping.
        *keys: The key at each level.

    Returns:
        The value, or None when a level is missing.
    """
    for key in keys:
        if not isinstance(found, Mapping):
            return None
        found = found.get(key)
    return found


def cell(value: object) -> str:
    """Writes one value for a Markdown table.

    Args:
        value: The value.

    Returns:
        A number to three places, "-" for nothing, else the text.
    """
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value).replace("|", "\\|")


def markdown(header: Sequence[str], lines: Iterable[Sequence[object]]) -> str:
    """Writes a Markdown table.

    Args:
        header: The column titles.
        lines: The rows' values.

    Returns:
        The table, ending in a newline.
    """
    written = [
        "| " + " | ".join(header) + " |",
        "|" + "---|" * len(header),
    ]
    written += [
        "| " + " | ".join(cell(value) for value in line) + " |"
        for line in lines
    ]
    return "\n".join(written) + "\n"


def listed(summary: Mapping[str, object], key: str) -> list[dict[str, object]]:
    """Reads one list of rows from a summary.

    Args:
        summary: What summarize returned.
        key: The list's key.

    Returns:
        Its rows.
    """
    found = summary.get(key)
    assert isinstance(found, list)
    return found


def headline(summary: Mapping[str, object]) -> str:
    """Writes the sentence that counts the questions.

    Args:
        summary: What summarize returned.

    Returns:
        The sentence, ending in a newline.
    """
    sound, novel, near, noisy = (
        cell(dig(summary, "questions", key))
        for key in ("sound", "novel", "near", "noisy")
    )
    reasons = json.dumps(dig(summary, "noisy", "reasons"))
    return (
        f"{sound} sound held-out questions ({novel} novel, {near} near"
        f" their history); {noisy} noisy, left out: {reasons}.\n"
    )


def retrieval(summary: Mapping[str, object]) -> str:
    """Writes every metric for every arm, condition and group.

    Args:
        summary: What summarize returned.

    Returns:
        The table.
    """
    header = (
        "arm",
        "history",
        "group",
        "n",
        "R@1",
        "R@5",
        "R@10",
        "cover@5",
        "R@1000 tokens",
        "R@2000 tokens",
        "evidence hit/miss/unscored",
        "evidence rate",
        "bridge R@5 (n)",
    )
    lines = []
    for row in listed(summary, "groups"):
        outcomes = "/".join(
            cell(dig(row, "evidence", key))
            for key in ("hit", "miss", "unscored")
        )
        bridged = cell(dig(row, "bridged", "recall"))
        named = cell(dig(row, "bridged", "count"))
        lines.append(
            (
                row["arm"],
                row["mode"],
                row["group"],
                row["count"],
                *(dig(row, "recall", str(top)) for top in scoring.TOPS),
                row["cover"],
                *(dig(row, "budget", str(limit)) for limit in scoring.BUDGETS),
                outcomes,
                dig(row, "evidence", "rate"),
                f"{bridged} ({named})",
            )
        )
    return markdown(header, lines)


def contrasts(summary: Mapping[str, object]) -> str:
    """Writes every paired comparison with its power.

    Args:
        summary: What summarize returned.

    Returns:
        The table.
    """
    header = (
        "first",
        "second",
        "metric",
        "group",
        "n",
        "effect",
        "95% CI",
        "MDE",
        "verdict",
    )
    lines = []
    for row in listed(summary, "comparisons"):
        low, high = cell(row["low"]), cell(row["high"])
        lines.append(
            (
                row["first"],
                row["second"],
                row["metric"],
                row["group"],
                row["count"],
                row["effect"],
                f"[{low}, {high}]",
                row["detectable"],
                row["verdict"],
            )
        )
    return markdown(header, lines)


def render(summary: Mapping[str, object]) -> str:
    """Writes a summary as Markdown tables.

    Args:
        summary: What summarize returned.

    Returns:
        The Markdown document.
    """
    keys = ("arm", "mode", "dimension", "value", "count", "recall")
    parts = [
        "# Bridge evaluation\n",
        headline(summary),
        "## Retrieval\n",
        retrieval(summary),
        "## Comparisons\n",
        "Effect is the first minus the second, with its 95% paired"
        " bootstrap interval and the minimum detectable effect (MDE) at"
        " 80% power. An interval that spans zero with an MDE above five"
        " points is underpowered, not a fail; so is any comparison of"
        " fewer than ten questions.\n",
        contrasts(summary),
        "## Recall at five by stratum\n",
        markdown(
            ("arm", "history", "dimension", "value", "n", "R@5"),
            ([row[key] for key in keys] for row in listed(summary, "strata")),
        ),
    ]
    return "\n".join(parts + extras(summary))


def extras(summary: Mapping[str, object]) -> list[str]:
    """Writes the haystack and replay sections, when they ran.

    Args:
        summary: What summarize returned.

    Returns:
        The sections' text, in order.
    """
    parts = []
    stacked = listed(summary, "haystack")
    if stacked:
        keys = ("arm", "kind", "scale", "injected", "real", "count", "recall")
        parts += [
            "## Haystack\n",
            markdown(
                ("arm", "decoys", "scale", "injected", "real", "n", "R@5"),
                ([row[key] for key in keys] for row in stacked),
            ),
        ]
    kinds = dig(summary, "replay", "kinds")
    assert isinstance(kinds, list)
    if kinds:
        fields = (
            "kind",
            "changes",
            "total",
            "truth",
            "flagged",
            "hits",
            "spurious",
            "precision",
            "recall",
        )
        parts += [
            "## Change replay\n",
            "Truth runs every statement before and after the change;"
            " flagged is what watch's impact reports; spurious is"
            " flagged though its results did not change.\n",
            markdown(
                (
                    "change",
                    "replays",
                    "items",
                    "truth",
                    "flagged",
                    "hits",
                    "spurious",
                    "precision",
                    "recall",
                ),
                ([row[key] for key in fields] for row in kinds),
            ),
        ]
    return parts


def write(
    result: harness.Result, folder: pathlib.Path
) -> tuple[pathlib.Path, pathlib.Path]:
    """Saves a result as bridge.json and bridge.md in a folder.

    Args:
        result: The harness result.
        folder: The folder; made when missing.

    Returns:
        The JSON file and the Markdown file.
    """
    folder.mkdir(parents=True, exist_ok=True)
    summary = summarize(result)
    saved = folder / JSON
    saved.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    text = folder / MARKDOWN
    text.write_text(render(summary), encoding="utf-8")
    return saved, text

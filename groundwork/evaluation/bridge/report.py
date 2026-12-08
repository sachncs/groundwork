# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Report: a bridge evaluation written as JSON and as Markdown tables.

summarize turns a harness result into plain lists and mappings that
JSON can hold: every metric for every arm and history condition,
separately for all questions, the novel ones and the near ones, each
with its count; recall at five by database, difficulty, shape and
novelty; the paired comparisons, each with its count, effect, 95%
interval, minimum detectable effect and verdict; the dominance of
each candidate's context over the table arm's at each budget; the
haystack, decoy copy and replay tables; the noisy questions with
their reasons; and every trial. render writes the same as Markdown,
and write saves both.

The arms are compared within each history condition: bridge against
table, harness against table, and harness against bridge. The arms
that mine history are also compared across conditions, full and
ablated against none and full against ablated, grouped by each
question's own novelty, so a win that comes only from reusing a near
copy of a past query shows.

Dominance asks, question by question, whether the gold columns a
candidate's context covers within a budget include every gold column
the table arm's covers, and whether they include strictly more. It
is reported for the bridge and harness arms against the table arm,
per condition and budget: the share of questions dominated, the
share covered strictly more with its interval, the mean coverage of
each, the paired difference with its interval, and the tokens each
context took.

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
CANDIDATES = (shelves.BRIDGE, shelves.HARNESS)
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


def reader(place: int) -> Metric:
    """Reads one budget's recall from a score.

    Args:
        place: The budget's place among those scored.

    Returns:
        The reader.
    """

    def read(score: scoring.Score) -> float | None:
        """Reads the recall within the budget.

        Args:
            score: A trial's score.

        Returns:
            The recall.
        """
        return score.budget[place]

    return read


def metrics(
    budgets: Sequence[int] = scoring.BUDGETS,
) -> dict[str, tuple[Metric, bool]]:
    """Names every metric compared, with whether it is pass or fail.

    Args:
        budgets: The budgets scored, in order.

    Returns:
        Recall at five, exact cover, the recall within each budget
        and evidence recovery, by name.
    """
    found: dict[str, tuple[Metric, bool]] = {
        PRIMARY: (lambda score: score.recall[scoring.TOPS.index(5)], False),
        "cover@5": (lambda score: float(score.cover), True),
    }
    for place, limit in enumerate(budgets):
        found[f"budget@{limit}"] = (reader(place), False)
    found["evidence"] = (evidence, True)
    return found


METRICS = metrics()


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


def tally(
    trials: Sequence[harness.Trial], budgets: Sequence[int]
) -> dict[str, object]:
    """Summarizes every metric over some trials.

    Args:
        trials: The trials of one arm, condition and group.
        budgets: The budgets scored, in order.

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
            for place, limit in enumerate(budgets)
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
                {"arm": arm, "mode": mode, "group": group}
                | tally(chosen, result.options.budgets)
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
    options: harness.Options,
) -> dict[str, object]:
    """Compares two runs on the questions both scored.

    Args:
        first: The first run's trials.
        second: The second run's trials.
        metric: The metric's name, as metrics names it.
        options: What was run; its budgets, seed and resamples
            apply.

    Returns:
        The comparison, as a JSON-ready mapping.
    """
    read, binary = metrics(options.budgets)[metric]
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
    found = power.contrast(ones, twos, options.seed, options.resamples, binary)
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
            for metric in metrics(options.budgets):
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
                            options,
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
                        options,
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
                    options,
                )
            )
    return rows


def dominance(result: harness.Result) -> list[dict[str, object]]:
    """Asks whether each candidate's context covers all the table arm's.

    Args:
        result: The harness result.

    Returns:
        One row per condition, budget and candidate arm the run
        scored with the table arm: the questions paired, the share
        whose gold columns covered include all the table arm's
        ("dominated"), the share that include strictly more
        ("strict", with its interval), each arm's mean coverage and
        tokens, and the paired difference in coverage with its
        interval.
    """
    options = result.options
    split = runs(result.trials)
    rows = []
    for mode in options.modes:
        table = {
            (trial.database, trial.name): trial
            for trial in split.get((shelves.TABLE, mode), [])
        }
        for place, limit in enumerate(options.budgets):
            for arm in CANDIDATES:
                paired = [
                    (trial.score, table[(trial.database, trial.name)].score)
                    for trial in split.get((arm, mode), [])
                    if (trial.database, trial.name) in table
                ]
                if paired:
                    rows.append(
                        {"arm": arm, "mode": mode, "budget": limit}
                        | dominated(paired, place, options)
                    )
    return rows


def dominated(
    paired: Sequence[tuple[scoring.Score, scoring.Score]],
    place: int,
    options: harness.Options,
) -> dict[str, object]:
    """Measures one candidate's dominance over the table arm.

    Args:
        paired: Each question's candidate score and table score.
        place: The budget's place among those scored.
        options: What was run; its seed and resamples apply.

    Returns:
        The row's measures, as dominance lists them.
    """
    ones = [set(one.covered[place]) for one, _ in paired]
    twos = [set(two.covered[place]) for _, two in paired]
    over = [float(two <= one) for one, two in zip(ones, twos)]
    strict = [float(two < one) for one, two in zip(ones, twos)]
    shares = power.contrast(
        strict, [0.0] * len(strict), options.seed, options.resamples, True
    )
    found = power.contrast(
        [one.budget[place] for one, _ in paired],
        [two.budget[place] for _, two in paired],
        options.seed,
        options.resamples,
    )
    return {
        "count": len(paired),
        "dominated": number(mean(over)),
        "strict": number(mean(strict)),
        "strictlow": number(shares.low),
        "stricthigh": number(shares.high),
        "coverage": number(mean([one.budget[place] for one, _ in paired])),
        "table": number(mean([two.budget[place] for _, two in paired])),
        "effect": number(found.effect),
        "low": number(found.low),
        "high": number(found.high),
        "tokens": number(mean([float(one.spent[place]) for one, _ in paired])),
        "spent": number(mean([float(two.spent[place]) for _, two in paired])),
    }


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


def copies(result: harness.Result) -> list[dict[str, object]]:
    """Lists the decoy copies the trials were scored on.

    Args:
        result: The harness result.

    Returns:
        One row per database: the kind of decoy, the scale asked
        for, and the decoy and real columns of its copy.
    """
    return [
        {
            "database": database,
            "kind": copy.kind,
            "scale": copy.scale,
            "injected": copy.injected,
            "real": copy.real,
        }
        for database, copy in result.copies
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
        "dominance": dominance(result),
        "haystack": stacks(result),
        "copies": copies(result),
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


def limits(summary: Mapping[str, object]) -> list[int]:
    """Reads the budgets a summary was scored within.

    Args:
        summary: What summarize returned.

    Returns:
        The budgets, in order.
    """
    found = dig(summary, "options", "budgets")
    assert isinstance(found, (list, tuple))
    return [int(limit) for limit in found]


def setting(summary: Mapping[str, object]) -> str:
    """Writes the sentence that says what every context was shown in.

    Args:
        summary: What summarize returned.

    Returns:
        The sentence, ending in a newline.
    """
    schema = dig(summary, "options", "schema")
    kind = dig(summary, "options", "decoys")
    spelled = ", ".join(str(limit) for limit in limits(summary))
    shown = (
        "only the tables and columns each arm reached, counted in its"
        " budget"
        if schema == "found"
        else "the whole schema, free"
    )
    scale = dig(summary, "options", "scale")
    among = (
        f"among {kind} decoys at {scale}x"
        if kind
        else "on the databases as they are"
    )
    return (
        f"Budgets of {spelled} tokens; schema {schema}: {shown}; scored"
        f" {among}.\n"
    )


def retrieval(summary: Mapping[str, object]) -> str:
    """Writes every metric for every arm, condition and group.

    Args:
        summary: What summarize returned.

    Returns:
        The table.
    """
    chosen = limits(summary)
    header = (
        "arm",
        "history",
        "group",
        "n",
        "R@1",
        "R@5",
        "R@10",
        "cover@5",
        *(f"R@{limit} tokens" for limit in chosen),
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
                *(dig(row, "budget", str(limit)) for limit in chosen),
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
        setting(summary),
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


def dominant(rows: Sequence[Mapping[str, object]]) -> str:
    """Writes the dominance rows as a table with a word on reading it.

    Args:
        rows: What dominance returned.

    Returns:
        The explanation and the table.
    """
    lines = []
    for row in rows:
        lower, upper = cell(row["strictlow"]), cell(row["stricthigh"])
        low, high = cell(row["low"]), cell(row["high"])
        coverage, table = cell(row["coverage"]), cell(row["table"])
        tokens, spent = cell(row["tokens"]), cell(row["spent"])
        lines.append(
            (
                row["mode"],
                row["budget"],
                row["arm"],
                row["count"],
                row["dominated"],
                row["strict"],
                f"[{lower}, {upper}]",
                f"{coverage} / {table}",
                row["effect"],
                f"[{low}, {high}]",
                f"{tokens} / {spent}",
            )
        )
    return (
        "Dominated is the share of questions whose context covers every"
        " gold column the table arm's covers; strict, the share that"
        " covers strictly more, with its 95% interval. The difference is"
        " the paired coverage, candidate minus table, with its 95%"
        " bootstrap interval.\n\n"
        + markdown(
            (
                "history",
                "budget",
                "arm",
                "n",
                "dominated",
                "strict",
                "95% CI",
                "coverage cand / table",
                "difference",
                "95% CI",
                "tokens cand / table",
            ),
            lines,
        )
    )


def extras(summary: Mapping[str, object]) -> list[str]:
    """Writes the haystack and replay sections, when they ran.

    Args:
        summary: What summarize returned.

    Returns:
        The sections' text, in order.
    """
    parts = []
    ruled = listed(summary, "dominance")
    if ruled:
        parts += ["## Dominance over the table arm\n", dominant(ruled)]
    made = listed(summary, "copies")
    if made:
        named = ("database", "kind", "scale", "injected", "real")
        parts += [
            "## Decoy copies\n",
            markdown(
                ("database", "decoys", "scale", "injected", "real"),
                ([row[field] for field in named] for row in made),
            ),
        ]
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

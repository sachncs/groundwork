# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Accuracy: a solving run written as JSON and as Markdown tables.

summarize turns a solving result into plain lists and mappings that
JSON can hold, and render writes the same as Markdown:

* execution accuracy for every arm and history condition, on the
  original and renamed databases, for all questions and for the
  novel and near ones by their own novelty, each with its count and
  its errors, timeouts and unanswered questions tallied apart; the
  bridge rows also count the questions novel against the history
  their bundle was built from, which under the ablated condition is
  every question;
* accuracy by database, difficulty and shape;
* paired comparisons, bridge, harness and agent each against table
  and against bare under each condition, and the agent arm against
  the harness and bridge arms under the same condition, each with
  its count, effect, 95% interval, minimum detectable effect and
  verdict (see power), so a group too small to decide says so
  instead of failing;
* the share of the gap to the evidence ceiling the bridge arm
  closes, (bridge - table) / (evidence - table), on the questions all
  three arms answered;
* the renamed drop: how much accuracy each arm loses on the renamed
  copy, paired by question. The evidence arm is a ceiling the
  product never has, and is labelled so wherever it appears;
* when the determinism check ran, the share of sampled prompts the
  model answered again with the identical reply.

write saves solve.json and solve.md in a folder.

For example:

    >>> from groundwork.evaluation.bridge import accuracy
    >>> accuracy.closed(0.5, 0.25, 0.75)
    0.5
    >>> accuracy.closed(0.5, 0.75, 0.75) is None
    True
"""

import collections
import json
import pathlib
from collections.abc import Iterable, Mapping, Sequence

from groundwork.evaluation.bridge import context
from groundwork.evaluation.bridge import determinism
from groundwork.evaluation.bridge import harness
from groundwork.evaluation.bridge import power
from groundwork.evaluation.bridge import report
from groundwork.evaluation.bridge import solving

ALL = report.ALL
GROUPS = report.GROUPS
DIMENSIONS = ("database", "difficulty", "shape")
SECONDS = (context.TABLE, context.BARE)
RIVALS = ((solving.AGENT, context.HARNESS), (solving.AGENT, context.BRIDGE))
JSON = "solve.json"
MARKDOWN = "solve.md"
CEILING = "evidence (ceiling)"

Key = tuple[str, str, str]


def label(arm: str) -> str:
    """Names an arm for people, marking the ceiling.

    Args:
        arm: The arm.

    Returns:
        The arm's name; the evidence arm is named as a ceiling.
    """
    return CEILING if arm == context.CEILING else arm


def runs(
    trials: Iterable[solving.Trial],
) -> dict[Key, list[solving.Trial]]:
    """Splits trials by variant, arm and history condition.

    Args:
        trials: The trials.

    Returns:
        The trials of each variant, arm and condition, in order.
    """
    found: dict[Key, list[solving.Trial]] = {}
    for trial in trials:
        key = (trial.variant, trial.arm, trial.mode)
        found.setdefault(key, []).append(trial)
    return found


def grouped(trial: solving.Trial, group: str) -> bool:
    """Reports whether a trial's question is in a novelty group.

    Args:
        trial: The trial.
        group: "all", "novel" or "near", by the question's own
            novelty against its database's whole history.

    Returns:
        True when it belongs.
    """
    return group == ALL or trial.intrinsic == group


def rate(trials: Sequence[solving.Trial]) -> float | None:
    """Measures the share of trials that returned the gold rows.

    Args:
        trials: The trials.

    Returns:
        The share, or None when there are none.
    """
    return report.mean([float(trial.correct()) for trial in trials])


def tally(trials: Sequence[solving.Trial]) -> dict[str, object]:
    """Summarizes some trials' outcomes.

    Args:
        trials: The trials of one variant, arm, condition and group.

    Returns:
        The count, each outcome's count, the accuracy, the mean notes
        tokens, and the count and accuracy of the trials novel
        against their bundle's own history.
    """
    counted = collections.Counter(trial.outcome for trial in trials)
    built = [trial for trial in trials if trial.novelty == harness.NOVEL]
    spent = report.mean([float(trial.spent) for trial in trials])
    return {
        "count": len(trials),
        **{outcome: counted[outcome] for outcome in solving.OUTCOMES},
        "accuracy": report.number(rate(trials)),
        "spent": report.number(spent),
        "built": {"count": len(built), "accuracy": report.number(rate(built))},
    }


def rows(result: solving.Result) -> list[dict[str, object]]:
    """Summarizes every variant, arm and condition for each group.

    Args:
        result: The solving result.

    Returns:
        One row per variant, arm, condition and group.
    """
    found = []
    for (variant, arm, mode), trials in runs(result.trials).items():
        for group in GROUPS:
            chosen = [trial for trial in trials if grouped(trial, group)]
            found.append(
                {"variant": variant, "arm": label(arm), "mode": mode}
                | {"group": group}
                | tally(chosen)
            )
    return found


def strata(result: solving.Result) -> list[dict[str, object]]:
    """Breaks accuracy down by database, difficulty and shape.

    Args:
        result: The solving result.

    Returns:
        One row per arm, condition, dimension and value, on the
        original databases.
    """
    found: list[dict[str, object]] = []
    for (variant, arm, mode), trials in runs(result.trials).items():
        if variant != solving.ORIGINAL:
            continue
        for dimension in DIMENSIONS:
            split: dict[str, list[solving.Trial]] = {}
            for trial in trials:
                split.setdefault(str(getattr(trial, dimension)), []).append(
                    trial
                )
            found += [
                {
                    "arm": label(arm),
                    "mode": mode,
                    "dimension": dimension,
                    "value": value,
                    "count": len(chosen),
                    "accuracy": report.number(rate(chosen)),
                }
                for value, chosen in sorted(split.items())
            ]
    return found


def pair(
    first: Sequence[solving.Trial],
    second: Sequence[solving.Trial],
    options: solving.Options,
) -> dict[str, object]:
    """Compares two runs on the questions both answered.

    Args:
        first: The first run's trials.
        second: The second run's trials.
        options: What was run; its seed and resamples apply.

    Returns:
        The comparison, first minus second, as a JSON-ready mapping.
    """
    others = {(trial.database, trial.name): trial for trial in second}
    ones, twos = [], []
    for trial in first:
        other = others.get((trial.database, trial.name))
        if other is not None:
            ones.append(float(trial.correct()))
            twos.append(float(other.correct()))
    found = power.contrast(
        ones, twos, options.seed, options.resamples, binary=True
    )
    paired = found.count > 0
    return {
        "count": found.count,
        "effect": report.number(found.effect) if paired else None,
        "low": report.number(found.low) if paired else None,
        "high": report.number(found.high) if paired else None,
        "detectable": report.number(found.detectable),
        "discordance": report.number(found.discordance),
        "verdict": found.verdict,
    }


def comparisons(result: solving.Result) -> list[dict[str, object]]:
    """Compares the arms that read history with the others.

    Each of the bridge, harness and agent arms is compared with the
    table and bare arms under each condition, and the agent arm with
    the harness and bridge arms under the same condition.

    Args:
        result: The solving result.

    Returns:
        One row per condition, first arm, second arm and group, on
        the original databases.
    """
    split = runs(result.trials)
    found = []
    for mode in result.options.modes:
        matches = [
            (first, arm, harness.NONE)
            for first in solving.MINES
            for arm in SECONDS
        ]
        matches += [(first, second, mode) for first, second in RIVALS]
        for first, second, held in matches:
            mined = split.get((solving.ORIGINAL, first, mode), [])
            other = split.get((solving.ORIGINAL, second, held), [])
            if not mined or not other:
                continue
            named = second if held == harness.NONE else f"{second} {held}"
            for group in GROUPS:
                chosen = [trial for trial in mined if grouped(trial, group)]
                found.append(
                    {
                        "first": f"{first} {mode}",
                        "second": named,
                        "group": group,
                    }
                    | pair(chosen, other, result.options)
                )
    return found


def closed(bridge: float, table: float, evidence: float) -> float | None:
    """Measures the share of the gap to the ceiling an arm closes.

    Args:
        bridge: The bridge arm's accuracy.
        table: The table arm's accuracy.
        evidence: The evidence ceiling's accuracy.

    Returns:
        (bridge - table) / (evidence - table), or None when the
        ceiling is no higher than the table arm.
    """
    if evidence <= table:
        return None
    return (bridge - table) / (evidence - table)


def gaps(result: solving.Result) -> list[dict[str, object]]:
    """Measures how much of the gap to the ceiling the bridge closes.

    Args:
        result: The solving result.

    Returns:
        One row per condition and group, on the questions the bridge,
        table and evidence arms all answered.
    """
    split = runs(result.trials)
    table = split.get((solving.ORIGINAL, context.TABLE, harness.NONE), [])
    ceiling = split.get((solving.ORIGINAL, context.EVIDENCE, harness.NONE), [])
    found = []
    for mode in result.options.modes:
        bridge = split.get((solving.ORIGINAL, context.BRIDGE, mode), [])
        if not bridge or not table or not ceiling:
            continue
        tables = {(trial.database, trial.name): trial for trial in table}
        tops = {(trial.database, trial.name): trial for trial in ceiling}
        for group in GROUPS:
            triples = []
            for trial in bridge:
                key = (trial.database, trial.name)
                if grouped(trial, group) and key in tables and key in tops:
                    triples.append((trial, tables[key], tops[key]))
            shares = [
                rate([triple[place] for triple in triples])
                for place in range(3)
            ]
            share = None
            if triples:
                share = closed(*(value or 0.0 for value in shares))
            found.append(
                {
                    "mode": mode,
                    "group": group,
                    "count": len(triples),
                    "bridge": report.number(shares[0]),
                    "table": report.number(shares[1]),
                    "evidence": report.number(shares[2]),
                    "closed": report.number(share),
                }
            )
    return found


def drops(result: solving.Result) -> list[dict[str, object]]:
    """Measures what each arm loses on the renamed copies.

    Args:
        result: The solving result.

    Returns:
        One row per arm, condition and group run on both variants:
        the accuracy on each, paired by question, and the drop as a
        comparison of the original minus the renamed.
    """
    split = runs(result.trials)
    found = []
    for (variant, arm, mode), copies in split.items():
        if variant != solving.RENAMED:
            continue
        originals = split.get((solving.ORIGINAL, arm, mode), [])
        names = {(trial.database, trial.name) for trial in copies}
        both = [
            trial
            for trial in originals
            if (trial.database, trial.name) in names
        ]
        for group in GROUPS:
            chosen = [trial for trial in both if grouped(trial, group)]
            found.append(
                {
                    "arm": arm,
                    "mode": mode,
                    "group": group,
                    "original": report.number(rate(chosen)),
                    "renamed": report.number(
                        rate(
                            [
                                trial
                                for trial in copies
                                if grouped(trial, group)
                            ]
                        )
                    ),
                }
                | pair(chosen, copies, result.options)
            )
    return found


def summarize(result: solving.Result) -> dict[str, object]:
    """Turns a solving result into what JSON can hold.

    Args:
        result: The solving result.

    Returns:
        The summary: the run, the counts, every table and every
        trial, with each tool call of an agent arm's trial.
    """
    options = result.options
    asked = {
        (trial.database, trial.name): trial.intrinsic
        for trial in result.trials
        if trial.variant == solving.ORIGINAL
    }
    return {
        "model": result.model,
        "options": {
            "arms": list(options.arms),
            "modes": list(options.modes),
            "databases": list(options.databases),
            "renamed": options.renamed,
            "budget": options.budget,
            "steps": options.steps,
            "deadline": options.deadline,
            "limit": options.limit,
            "seed": options.seed,
            "resamples": options.resamples,
            "schema": options.schema,
            "decoys": options.decoys,
            "scale": options.scale,
        },
        "questions": {
            "asked": len(asked),
            "novel": sum(
                1 for kind in asked.values() if kind == harness.NOVEL
            ),
            "near": sum(1 for kind in asked.values() if kind == harness.NEAR),
            "noisy": result.noisy,
            "unrenamed": len(result.unrenamed),
        },
        "accuracy": rows(result),
        "strata": strata(result),
        "comparisons": comparisons(result),
        "gaps": gaps(result),
        "drops": drops(result),
        "unrenamed": [
            {"database": database, "id": name, "reason": reason}
            for database, name, reason in result.unrenamed
        ],
        "trials": [
            {
                "database": trial.database,
                "id": trial.name,
                "arm": trial.arm,
                "mode": trial.mode,
                "variant": trial.variant,
                "novelty": trial.novelty,
                "intrinsic": trial.intrinsic,
                "shape": trial.shape,
                "difficulty": trial.difficulty,
                "outcome": trial.outcome,
                "spent": trial.spent,
                "sql": trial.sql,
                "detail": trial.detail,
                "trace": [
                    {
                        "tool": step.name,
                        "given": step.given,
                        "tokens": step.tokens,
                        "note": step.note,
                        "text": step.text,
                    }
                    for step in trial.trace
                ],
            }
            for trial in result.trials
        ],
        "failures": list(result.failures),
        "skipped": {
            "count": len(result.skipped),
            "columns": list(result.skipped),
        },
        "determinism": steadiness(result.repeated),
    }


def steadiness(
    found: determinism.Determinism | None,
) -> dict[str, object] | None:
    """Writes what the determinism check found.

    Args:
        found: The check's finding; None when it did not run.

    Returns:
        The prompts asked again, the identical replies, the failed
        ones and the identical share; None when it did not run.
    """
    if found is None:
        return None
    return {
        "asked": found.asked,
        "identical": found.identical,
        "failed": found.failed,
        "fraction": report.number(found.fraction()),
    }


def interval(row: Mapping[str, object]) -> str:
    """Writes a comparison's interval.

    Args:
        row: The comparison.

    Returns:
        "[low, high]".
    """
    low, high = report.cell(row.get("low")), report.cell(row.get("high"))
    return f"[{low}, {high}]"


def fresh(row: Mapping[str, object]) -> str:
    """Writes the count and accuracy of the questions novel to a bundle.

    Args:
        row: One accuracy row.

    Returns:
        "n (accuracy)".
    """
    count = report.cell(report.dig(row, "built", "count"))
    share = report.cell(report.dig(row, "built", "accuracy"))
    return f"{count} ({share})"


def accuracies(summary: Mapping[str, object]) -> str:
    """Writes the accuracy table.

    Args:
        summary: What summarize returned.

    Returns:
        The table.
    """
    header = (
        "variant",
        "arm",
        "history",
        "group",
        "n",
        "accuracy",
        "correct/wrong/error/timeout/unanswered",
        "notes tokens",
        "novel vs bundle n (accuracy)",
    )
    lines = [
        (
            row["variant"],
            row["arm"],
            row["mode"],
            row["group"],
            row["count"],
            row["accuracy"],
            "/".join(str(row[outcome]) for outcome in solving.OUTCOMES),
            row["spent"],
            fresh(row),
        )
        for row in report.listed(summary, "accuracy")
    ]
    return report.markdown(header, lines)


def contrasts(summary: Mapping[str, object]) -> str:
    """Writes the paired comparisons.

    Args:
        summary: What summarize returned.

    Returns:
        The table.
    """
    header = ("first", "second", "group", "n", "effect", "95% CI", "MDE")
    lines = [
        (
            row["first"],
            row["second"],
            row["group"],
            row["count"],
            row["effect"],
            interval(row),
            row["detectable"],
            row["verdict"],
        )
        for row in report.listed(summary, "comparisons")
    ]
    return report.markdown((*header, "verdict"), lines)


def shown(summary: Mapping[str, object]) -> str:
    """Writes the sentence that says what every arm was shown.

    Args:
        summary: What summarize returned.

    Returns:
        The sentence, ending in a newline.
    """
    budget = report.cell(report.dig(summary, "options", "budget"))
    kind = report.dig(summary, "options", "decoys")
    scale = report.dig(summary, "options", "scale")
    among = f" Asked among {kind} decoys at {scale}x." if kind else ""
    if report.dig(summary, "options", "schema") == "found":
        return (
            "Every arm shows only the tables and columns its own"
            " retrieval reached, and that schema and its notes share"
            f" one budget of {budget} tokens; the evidence and bare arms"
            f" reach none.{among}\n"
        )
    return (
        "Every arm shows the same whole schema, and its notes within"
        f" the same budget of {budget} tokens.{among}\n"
    )


def render(summary: Mapping[str, object]) -> str:
    """Writes a summary as Markdown tables.

    Args:
        summary: What summarize returned.

    Returns:
        The Markdown document.
    """
    asked, novel, near, noisy, unrenamed = (
        report.cell(report.dig(summary, "questions", key))
        for key in ("asked", "novel", "near", "noisy", "unrenamed")
    )
    model = report.cell(summary.get("model"))
    keys = ("arm", "mode", "dimension", "value", "count", "accuracy")
    gapped = ("mode", "group", "count", "bridge", "table", "evidence")
    dropped = ("arm", "mode", "group", "count", "original", "renamed")
    parts = [
        "# Execution accuracy\n",
        f"Model {model}: {asked} sound"
        f" held-out questions ({novel} novel, {near} near their"
        f" history); {noisy} noisy, left out; {unrenamed} left out of"
        " the renamed runs.\n",
        shown(summary),
        "The evidence arm shows the suite's own hint: it is a ceiling,"
        " never something the product has. Errors, timeouts and"
        " questions the model left unanswered count as wrong.\n",
        "## Accuracy\n",
        accuracies(summary),
        "## Comparisons\n",
        "Effect is the first minus the second in accuracy, with its 95%"
        " paired bootstrap interval and the minimum detectable effect"
        " (MDE) at 80% power. An interval that spans zero with an MDE"
        " above five points is underpowered, not a fail; so is any"
        " comparison of fewer than ten questions.\n",
        contrasts(summary),
        "## Gap to the ceiling closed\n",
        "(bridge - table) / (evidence - table), on the questions all"
        " three answered; none when the ceiling is no higher than the"
        " table arm.\n",
        report.markdown(
            (*gapped, "closed"),
            (
                [row[key] for key in (*gapped, "closed")]
                for row in report.listed(summary, "gaps")
            ),
        ),
        "## Renamed drop\n",
        "Accuracy on the original minus accuracy on the renamed copy,"
        " paired by question. A large drop says the model answered from"
        " memory of the public suite; part of any drop is also the"
        " meaning names carry and tokens do not.\n",
        report.markdown(
            (*dropped, "drop", "95% CI", "verdict"),
            (
                [row[key] for key in dropped]
                + [row["effect"], interval(row), row["verdict"]]
                for row in report.listed(summary, "drops")
            ),
        ),
        "## Accuracy by stratum\n",
        report.markdown(
            ("arm", "history", "dimension", "value", "n", "accuracy"),
            (
                [row[key] for key in keys]
                for row in report.listed(summary, "strata")
            ),
        ),
        *repeats(summary),
    ]
    return "\n".join(parts)


def repeats(summary: Mapping[str, object]) -> list[str]:
    """Writes the determinism section, when the check ran.

    Args:
        summary: What summarize returned.

    Returns:
        The heading and its sentence; nothing when it did not run.
    """
    found = summary.get("determinism")
    if not isinstance(found, Mapping):
        return []
    asked, identical, failed, share = (
        report.cell(found.get(key))
        for key in ("asked", "identical", "failed", "fraction")
    )
    return [
        "## Determinism\n",
        f"{identical} of {asked} sampled prompts, asked again past the"
        f" cache, got the identical reply ({share} of those answered);"
        f" {failed} failed when asked again.\n",
    ]


def write(
    result: solving.Result, folder: pathlib.Path
) -> tuple[pathlib.Path, pathlib.Path]:
    """Saves a result as solve.json and solve.md in a folder.

    Args:
        result: The solving result.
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

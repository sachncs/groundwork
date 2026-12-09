# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Evidence: one evaluation's verdicts, kept for the gate.

The report's JSON is a summary for machines to read; the gate needs
the verdicts themselves, with what they evaluated: the audits each
family's dual gold passed and, when the harness tested itself, how
many mutations it caught. evaluate writes them here beside the
report, and deploy and evolve read them back. Values that JSON cannot
hold, such as decimals and dates, are kept as their text.

Typical use:

    >>> from groundwork.cli import evidence
    >>> from groundwork.core import values
    >>> from groundwork.evaluation import report
    >>> from groundwork.release import gate
    >>> question = values.Question(
    ...     name="q", text="?", family="f", judge="number",
    ...     gold=values.Gold(kind="number", value=7),
    ...     split=values.Split.HOLDOUT)
    >>> verdict = values.Verdict(values.Trial(question, "full"),
    ...                          "number", True,
    ...                          answer=values.Answer(text="7"))
    >>> kept = gate.Evidence(report.Report((verdict,)), "0123abc",
    ...                      "c0ffee42")
    >>> back = evidence.parse(evidence.dump(kept))
    >>> back.commit, back.report.verdicts[0].trial.question.split
    ('0123abc', <Split.HOLDOUT: 'holdout'>)
"""

import json
import pathlib
from collections.abc import Mapping
from typing import Any

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import report
from groundwork.evaluation import sensitivity
from groundwork.release import gate
from groundwork.server import server

VERSION = 1
NAME = "evidence.json"


def dump(kept: gate.Evidence) -> str:
    """Writes evidence as JSON.

    Args:
        kept: The evaluation and what it evaluated.

    Returns:
        The JSON text.
    """
    result = kept.report
    measured = kept.sensitivity
    return json.dumps(
        {
            "version": VERSION,
            "commit": kept.commit,
            "config": kept.config,
            "seed": result.seed,
            "resamples": result.resamples,
            "pools": dict(result.pools),
            "audits": server.plain(dict(result.audits)),
            "sensitivity": server.plain(measured),
            "trials": server.plain(result.trials),
            "verdicts": server.plain(result.verdicts),
        },
        indent=2,
    )


def audits(node: object) -> dict[str, report.Audit]:
    """Reads the audits each family's dual gold passed.

    Args:
        node: The parsed audits, or None for evidence without them.

    Returns:
        Each family's audit, by family name.
    """
    if node is None:
        return {}
    return {
        str(family): report.Audit(
            relations=bool(mapping(entry, "audit").get("relations", False)),
            passed=bool(mapping(entry, "audit").get("passed", False)),
        )
        for family, entry in mapping(node, "audits").items()
    }


def caught(node: object) -> sensitivity.Sensitivity | None:
    """Reads the harness's mutation self-test, if it ran.

    Args:
        node: The parsed self-test, or None when it did not run.

    Returns:
        The sensitivity, or None.
    """
    if node is None:
        return None
    fields = mapping(node, "sensitivity")
    detail = mapping(fields.get("detail", {}), "sensitivity.detail")
    return sensitivity.Sensitivity(
        caught=int(fields["caught"]),
        total=int(fields["total"]),
        detail={str(name): str(words) for name, words in detail.items()},
    )


def mapping(node: object, where: str) -> Mapping[str, Any]:
    """Reads a JSON object.

    Args:
        node: The parsed node.
        where: What the node is, for messages.

    Returns:
        The object.

    Raises:
        groundwork.core.errors.Invalid: The node is not an object.
    """
    if not isinstance(node, dict):
        raise errors.Invalid(f"evidence: {where} is not an object")
    return node


def gold(node: object) -> values.Gold:
    """Reads a question's gold.

    Args:
        node: The parsed gold.

    Returns:
        The gold.
    """
    fields = mapping(node, "gold")
    terms = mapping(fields.get("terms", {}), "gold.terms")
    return values.Gold(
        kind=str(fields["kind"]),
        value=fields.get("value"),
        tolerance=float(fields.get("tolerance", 0.0)),
        oracle=str(fields.get("oracle", "construction")),
        terms={str(name): float(term) for name, term in terms.items()},
    )


def question(node: object) -> values.Question:
    """Reads a question.

    Args:
        node: The parsed question.

    Returns:
        The question. A scenario is kept with its opening and intent.
    """
    fields = mapping(node, "question")
    scenario = fields.get("scenario")
    return values.Question(
        name=str(fields["name"]),
        text=str(fields["text"]),
        family=str(fields["family"]),
        judge=str(fields["judge"]),
        gold=gold(fields["gold"]),
        expect=values.Expectation(fields.get("expect", "answered")),
        split=values.Split(fields.get("split", "dev")),
        identity=fields.get("identity"),
        tags=tuple(str(tag) for tag in fields.get("tags", ())),
        scenario=(
            None
            if scenario is None
            else values.Scenario(
                opening=str(mapping(scenario, "scenario")["opening"]),
                intent=str(mapping(scenario, "scenario")["intent"]),
            )
        ),
        gates=bool(fields.get("gates", True)),
    )


def trial(node: object) -> values.Trial:
    """Reads a trial.

    Args:
        node: The parsed trial.

    Returns:
        The trial.
    """
    fields = mapping(node, "trial")
    return values.Trial(
        question=question(fields["question"]),
        arm=str(fields["arm"]),
        run=int(fields.get("run", 0)),
        seed=int(fields.get("seed", 0)),
    )


def receipt(node: object) -> values.Receipt:
    """Reads a receipt.

    Args:
        node: The parsed receipt.

    Returns:
        The receipt; cells keep their JSON values.
    """
    fields = mapping(node, "receipt")
    return values.Receipt(
        source=str(fields["source"]),
        statement=str(fields["statement"]),
        job=fields.get("job"),
        bytes=int(fields.get("bytes", 0)),
        columns=tuple(str(column) for column in fields.get("columns", ())),
        rows=tuple(tuple(row) for row in fields.get("rows", ())),
        billed=int(fields.get("billed", 0)),
    )


def answer(node: object) -> values.Answer | None:
    """Reads an answer, if the verdict holds one.

    Args:
        node: The parsed answer, or None.

    Returns:
        The answer, or None.
    """
    if node is None:
        return None
    fields = mapping(node, "answer")
    return values.Answer(
        text=str(fields["text"]),
        numbers=tuple(float(found) for found in fields.get("numbers", ())),
        receipts=tuple(receipt(found) for found in fields.get("receipts", ())),
        concepts=tuple(str(path) for path in fields.get("concepts", ())),
        refused=bool(fields.get("refused", False)),
        statement=fields.get("statement"),
        denied=bool(fields.get("denied", False)),
    )


def verdict(node: object) -> values.Verdict:
    """Reads a verdict.

    Args:
        node: The parsed verdict.

    Returns:
        The verdict.
    """
    fields = mapping(node, "verdict")
    return values.Verdict(
        trial=trial(fields["trial"]),
        judge=str(fields["judge"]),
        passed=bool(fields["passed"]),
        reason=str(fields.get("reason", "")),
        answer=answer(fields.get("answer")),
    )


def parse(text: str) -> gate.Evidence:
    """Reads evidence from its JSON.

    Args:
        text: The JSON text dump wrote.

    Returns:
        The evidence.

    Raises:
        groundwork.core.errors.Invalid: The text is not evidence this
            version can read.
    """
    try:
        fields = mapping(json.loads(text), "the file")
        if fields.get("version") != VERSION:
            raise errors.Invalid("evidence: unknown version")
        result = report.Report(
            verdicts=tuple(verdict(node) for node in fields["verdicts"]),
            pools={str(k): str(v) for k, v in fields["pools"].items()},
            trials=tuple(trial(node) for node in fields["trials"]),
            seed=int(fields["seed"]),
            resamples=int(fields["resamples"]),
            audits=audits(fields.get("audits")),
        )
        return gate.Evidence(
            report=result,
            commit=str(fields["commit"]),
            config=str(fields["config"]),
            sensitivity=caught(fields.get("sensitivity")),
        )
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise errors.Invalid(f"evidence: {error}") from error


def read(path: pathlib.Path) -> gate.Evidence:
    """Reads evidence from a file, or from a run folder that holds one.

    Args:
        path: The evidence file, or the run folder.

    Returns:
        The evidence.

    Raises:
        groundwork.core.errors.Invalid: The file cannot be read or is
            not evidence.
    """
    file = path / NAME if path.is_dir() else path
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as error:
        raise errors.Invalid(f"{file}: {error}") from error
    return parse(text)

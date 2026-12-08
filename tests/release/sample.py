# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Samples: the evidence and releases the release tests share."""

from collections.abc import Sequence

from groundwork.core import values
from groundwork.evaluation import report
from groundwork.release import gate
from groundwork.release import plan

COMMIT = "0123abc"
CONFIG = "c0ffee42"
GROUP = "analysts@acme.com"
NUMBER = "123456789012"
SCHEDULER = "scheduler@acme.iam.gserviceaccount.com"
WORKER = "worker@acme.iam.gserviceaccount.com"
HOLDOUT = values.Split.HOLDOUT
Expectation = values.Expectation


def verdict(
    name: str,
    arm: str = "full",
    passed: bool = True,
    judge: str = "number",
    expect: Expectation = Expectation.ANSWERED,
    tags: tuple[str, ...] = (),
) -> values.Verdict:
    """Builds a holdout verdict on one question.

    The answer is refused exactly when the question expects a refusal
    and the verdict passed, or when an answerable one failed with the
    "refusal" judge.

    Args:
        name: The question's name.
        arm: The arm.
        passed: Whether the verdict passed.
        judge: The judge's name.
        expect: The question's expected outcome.
        tags: The question's tags.

    Returns:
        The verdict, with an answer.
    """
    question = values.Question(
        name=name,
        text="?",
        family="f",
        judge=judge,
        gold=values.Gold(kind="number", value=1),
        expect=expect,
        split=HOLDOUT,
        tags=tags,
    )
    wanted = expect == Expectation.REFUSED
    refused = passed == wanted if judge == "refusal" else False
    return values.Verdict(
        trial=values.Trial(question=question, arm=arm),
        judge=judge,
        passed=passed,
        reason="" if passed else "wrong",
        answer=values.Answer(text="1", refused=refused),
    )


def healthy(full: bool = True, stripped: bool = False) -> list[values.Verdict]:
    """Builds the verdicts of a run that passes every rule but lift.

    Args:
        full: Whether the full arm passes the ten number questions.
        stripped: Whether the stripped arm passes them.

    Returns:
        Ten number questions for both arms, one passing access case
        and one correctly declined refusal question.
    """
    found = [
        verdict(f"q{index}", arm, passed)
        for index in range(10)
        for arm, passed in (("full", full), ("stripped", stripped))
    ]
    found.append(verdict("a", judge="access", expect=Expectation.HIDDEN))
    found.append(verdict("r", judge="refusal", expect=Expectation.REFUSED))
    return found


def evidence(
    verdicts: Sequence[values.Verdict],
    commit: str = COMMIT,
    config: str = CONFIG,
) -> gate.Evidence:
    """Wraps verdicts as the evidence of one evaluation.

    Args:
        verdicts: The verdicts.
        commit: The bundle commit.
        config: The config hash.

    Returns:
        The evidence, resampled cheaply for speed.
    """
    return gate.Evidence(
        report.Report(verdicts=tuple(verdicts), resamples=200),
        commit=commit,
        config=config,
    )


def release(mode: str = "user", auth: str = "oauth") -> plan.Release:
    """Builds a release of the commit and config the tests admit.

    Group mode grants GROUP; IAP adds the project NUMBER.

    Args:
        mode: The access mode.
        auth: How callers are authenticated.

    Returns:
        The release.
    """
    return plan.Release(
        project="acme",
        region="us-central1",
        service="groundwork",
        job="groundwork-job",
        image="us-docker.pkg.dev/acme/images/groundwork",
        account="server@acme.iam.gserviceaccount.com",
        commit=COMMIT,
        config=CONFIG,
        mode=mode,
        auth=auth,
        scheduler=SCHEDULER,
        worker=WORKER,
        groups=(GROUP,) if mode == "group" else (),
        number=NUMBER if auth == "iap" else "",
    )

# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Gate: the decision that admits a bundle to deploy.

A gate weighs the evidence of one evaluation: its report, the bundle
commit it ran against and the hash of the configuration it ran with.
Evidence that names neither is refused, because a release must say
exactly what was evaluated.

The first deploy is admitted only when the full arm beats the
stripped arm on holdout, with the low bound of the paired lift's
interval above zero. A later deploy is compared with the deployed
release instead: it is blocked when the high bound of the lift over
the previous release is below zero, or when a question tagged
critical flips to wrong. Every deploy is blocked when any access
case fails, since authorization has zero tolerance; when abstention
on holdout falls below the policy; and when the report is withheld
because too many trials gave no output.

Every blocking reason is listed. An admitted decision lists what
passed, so a decision is never silent.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation import report
    >>> from groundwork.release import gate
    >>> question = values.Question(
    ...     name="q", text="?", family="f", judge="number",
    ...     gold=values.Gold(kind="number", value=1),
    ...     split=values.Split.HOLDOUT)
    >>> verdicts = tuple(
    ...     values.Verdict(values.Trial(question, arm), "number",
    ...                    passed, answer=values.Answer(text="1"))
    ...     for arm, passed in (("full", True), ("stripped", False)))
    >>> evidence = gate.Evidence(
    ...     report.Report(verdicts, resamples=100), commit="", config="")
    >>> decision = gate.admit(evidence, None)
    >>> decision.admitted
    False
    >>> decision.reasons[0]
    'the report names no bundle commit'
"""

import dataclasses
import re

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import report
from groundwork.evaluation import statistics
from groundwork.evaluation.judges import access

COMMIT = re.compile(r"^[0-9a-f]{7,40}$")
HASH = re.compile(r"^[0-9a-f]{7,63}$")
CRITICAL = "critical"
CURRENT = "current"
PREVIOUS = "previous"
HOLDOUT = values.Split.HOLDOUT


@dataclasses.dataclass(frozen=True, slots=True)
class Policy:
    """What the gate requires, as the settings chapter states it.

    Attributes:
        product: The arm that ships.
        baseline: The arm the first deploy must beat.
        refusals: The lowest share of holdout questions that expect a
            refusal the product may fail to decline.
        wrong: The highest share of answerable holdout questions the
            product may wrongly decline.
        holdout: True to require the holdout rules to pass.
        access: True to require every access case to pass.
    """

    product: str = "full"
    baseline: str = "stripped"
    refusals: float = 0.9
    wrong: float = 0.05
    holdout: bool = True
    access: bool = True


@dataclasses.dataclass(frozen=True, slots=True)
class Evidence:
    """One evaluation and exactly what it evaluated.

    Attributes:
        report: The evaluation's report.
        commit: The bundle commit the evaluation ran against.
        config: The hash of the configuration it ran with.
    """

    report: report.Report
    commit: str
    config: str


@dataclasses.dataclass(frozen=True, slots=True)
class Finding:
    """The outcome of one gate rule.

    Attributes:
        passed: True when the rule is satisfied.
        reason: What the rule found, for people.
    """

    passed: bool
    reason: str


@dataclasses.dataclass(frozen=True, slots=True)
class Decision:
    """Whether a bundle may deploy, and why.

    Attributes:
        admitted: True when every rule passed.
        reasons: Every blocking reason when refused; what passed when
            admitted. Never empty.
        commit: The bundle commit the decision is about.
        config: The configuration hash the decision is about.
    """

    admitted: bool
    reasons: tuple[str, ...]
    commit: str = ""
    config: str = ""

    def __post_init__(self) -> None:
        """Refuses a decision that gives no reason.

        Raises:
            groundwork.core.errors.Invalid: The reasons are empty.
        """
        if not self.reasons:
            raise errors.Invalid("a gate decision must give its reasons")


def provenance(evidence: Evidence) -> list[Finding]:
    """Rules whether the evidence names its commit and configuration.

    Args:
        evidence: The evaluation under judgement.

    Returns:
        One finding for the commit and one for the configuration.
    """
    found = []
    for name, value, pattern in (
        ("bundle commit", evidence.commit, COMMIT),
        ("config hash", evidence.config, HASH),
    ):
        if not value:
            found.append(Finding(False, f"the report names no {name}"))
        elif not pattern.match(value):
            found.append(Finding(False, f"{value!r} is not a {name}"))
        else:
            found.append(Finding(True, f"the {name} is {value}"))
    return found


def health(result: report.Report) -> Finding:
    """Rules whether enough trials gave output to trust the report.

    Args:
        result: The report.

    Returns:
        The finding, failing when the headline is withheld.
    """
    share = result.health()
    if result.withheld():
        return Finding(
            False,
            f"the report is withheld: {share:.1%} of trials gave no output",
        )
    return Finding(True, f"{share:.1%} of trials gave no output")


def describe(interval: statistics.Interval, one: str, other: str) -> str:
    """Words a holdout lift for a reason.

    Args:
        interval: The lift.
        one: The arm whose accuracy comes first.
        other: The arm it is compared with.

    Returns:
        The lift with its 90% interval.
    """
    estimate, low, high = interval.estimate, interval.low, interval.high
    return (
        f"the holdout lift of {one} over {other} is {estimate:+.1%}"
        f" (90% interval {low:+.1%} to {high:+.1%})"
    )


def first(result: report.Report, policy: Policy) -> Finding:
    """Rules the first deploy: the product must beat the baseline.

    Args:
        result: The report of the candidate.
        policy: The gate's policy.

    Returns:
        The finding, passing when the lift's low bound is above zero.
    """
    try:
        interval = result.lift(policy.product, policy.baseline, HOLDOUT)
    except errors.Invalid:
        return Finding(
            False,
            f"{policy.product} and {policy.baseline} share no holdout"
            " question, so the first deploy cannot be judged",
        )
    words = describe(interval, policy.product, policy.baseline)
    if interval.low > 0:
        return Finding(True, words)
    return Finding(False, f"{words}; the first deploy needs a low bound > 0")


def rename(verdict: values.Verdict, arm: str) -> values.Verdict:
    """Moves a verdict to another arm's name.

    Args:
        verdict: The verdict.
        arm: The new arm name.

    Returns:
        A copy of the verdict whose trial names the new arm.
    """
    trial = dataclasses.replace(verdict.trial, arm=arm)
    return dataclasses.replace(verdict, trial=trial)


def combine(
    current: report.Report, previous: report.Report, arm: str
) -> report.Report:
    """Puts the product arm of two reports side by side in one.

    Args:
        current: The candidate's report.
        previous: The deployed release's report.
        arm: The product arm in both.

    Returns:
        A report whose arms are CURRENT and PREVIOUS, with the
        current report's pools, seed and resamples.
    """
    verdicts = [
        rename(verdict, name)
        for name, source in ((CURRENT, current), (PREVIOUS, previous))
        for verdict in source.verdicts
        if verdict.trial.arm == arm
    ]
    return report.Report(
        verdicts=tuple(verdicts),
        pools={**previous.pools, **current.pools},
        seed=current.seed,
        resamples=current.resamples,
    )


def regression(
    current: report.Report, previous: report.Report, policy: Policy
) -> Finding:
    """Rules a later deploy: no credible loss against the deployed one.

    Args:
        current: The candidate's report.
        previous: The deployed release's report.
        policy: The gate's policy.

    Returns:
        The finding, failing when the lift's high bound is below zero.
    """
    paired = combine(current, previous, policy.product)
    try:
        interval = paired.lift(CURRENT, PREVIOUS, HOLDOUT)
    except errors.Invalid:
        return Finding(
            False, "the previous release shares no holdout question"
        )
    words = describe(interval, CURRENT, PREVIOUS)
    if interval.high < 0:
        return Finding(False, f"{words}; the release credibly regressed")
    return Finding(True, words)


def critical(
    current: report.Report, previous: report.Report, policy: Policy
) -> list[Finding]:
    """Rules that no critical question flips to wrong.

    Args:
        current: The candidate's report.
        previous: The deployed release's report.
        policy: The gate's policy.

    Returns:
        One failing finding per critical question that broke, or one
        passing finding when none did.
    """
    tagged = {
        verdict.trial.question.name
        for verdict in current.verdicts
        if CRITICAL in verdict.trial.question.tags
    }
    paired = combine(current, previous, policy.product)
    broken = [
        name
        for name, flip in paired.flips(PREVIOUS, CURRENT).items()
        if flip == "broken" and name in tagged
    ]
    if not broken:
        return [Finding(True, "no critical question flipped to wrong")]
    return [
        Finding(False, f"critical question {name} flipped to wrong")
        for name in broken
    ]


def authorization(result: report.Report) -> list[Finding]:
    """Rules that every access case passed, with zero tolerance.

    Every run of every gating access case in every arm counts, so a
    single leak blocks the deploy.

    Args:
        result: The candidate's report.

    Returns:
        One failing finding per failed run, or one passing finding.
    """
    cases = [
        verdict
        for verdict in result.verdicts
        if verdict.judge == access.Access.name and verdict.trial.question.gates
    ]
    if not cases:
        return [Finding(False, "the report holds no access case")]
    failed = [
        Finding(
            False,
            f"access case {verdict.trial.question.name} failed in"
            f" {verdict.trial.arm} run {verdict.trial.run}:"
            f" {verdict.reason}",
        )
        for verdict in cases
        if not verdict.passed
    ]
    return failed or [Finding(True, f"all {len(cases)} access runs passed")]


def declines(result: report.Report, arm: str) -> tuple[list[bool], list[bool]]:
    """Rules, per holdout question, whether the arm declined it.

    A question is declined when most of its runs refused. Only gating
    holdout questions of the gold pool count.

    Args:
        result: The report.
        arm: The arm.

    Returns:
        Whether each question that expects a refusal was declined,
        and whether each answerable question was declined, in name
        order.
    """
    runs: dict[str, list[values.Verdict]] = {}
    for verdict in result.verdicts:
        question = verdict.trial.question
        if (
            verdict.trial.arm == arm
            and question.split == HOLDOUT
            and question.gates
            and result.place(question) == report.GOLD
        ):
            runs.setdefault(question.name, []).append(verdict)
    expected: list[bool] = []
    answerable: list[bool] = []
    for name in sorted(runs):
        verdicts = runs[name]
        refused = sum(
            1
            for verdict in verdicts
            if verdict.answer is not None and verdict.answer.refused
        )
        declined = 2 * refused > len(verdicts)
        expect = verdicts[0].trial.question.expect
        if expect == values.Expectation.REFUSED:
            expected.append(declined)
        elif expect == values.Expectation.ANSWERED:
            answerable.append(declined)
    return expected, answerable


def abstention(result: report.Report, policy: Policy) -> list[Finding]:
    """Rules that the product declines exactly when it should.

    Args:
        result: The candidate's report.
        policy: The gate's policy.

    Returns:
        One finding for refusal accuracy and one for wrong refusals.
    """
    expected, answerable = declines(result, policy.product)
    found = []
    if expected:
        share = sum(expected) / len(expected)
        words = f"refusal accuracy on holdout is {share:.1%}"
        if share < policy.refusals:
            words += f", below {policy.refusals:.1%}"
        found.append(Finding(share >= policy.refusals, words))
    else:
        found.append(Finding(True, "no holdout question expects a refusal"))
    if answerable:
        share = sum(answerable) / len(answerable)
        words = f"{share:.1%} of answerable holdout questions were declined"
        if share > policy.wrong:
            words += f", above {policy.wrong:.1%}"
        found.append(Finding(share <= policy.wrong, words))
    else:
        found.append(Finding(True, "no answerable holdout question"))
    return found


def admit(
    current: Evidence,
    previous: Evidence | None,
    policy: Policy = Policy(),
) -> Decision:
    """Decides whether the candidate may deploy.

    Args:
        current: The candidate's evaluation.
        previous: The deployed release's evaluation, or None for the
            first deploy.
        policy: What the gate requires.

    Returns:
        The decision: admitted only when every rule passed, with
        every blocking reason otherwise.
    """
    result = current.report
    findings = [*provenance(current), health(result)]
    if policy.holdout:
        if previous is None:
            findings.append(first(result, policy))
        else:
            findings.append(regression(result, previous.report, policy))
        findings += abstention(result, policy)
    if previous is not None:
        findings += critical(result, previous.report, policy)
    if policy.access:
        findings += authorization(result)
    blocked = tuple(found.reason for found in findings if not found.passed)
    return Decision(
        admitted=not blocked,
        reasons=blocked or tuple(found.reason for found in findings),
        commit=current.commit,
        config=current.config,
    )

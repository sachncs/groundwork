# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Plan: the exact commands that ship one release.

A release is one image, pinned to one bundle commit, run two ways: as
the MCP server on a Cloud Run service, and as a Cloud Run job whose
arguments select its mode, watch, evaluate or extract. Cloud Scheduler
triggers the job's watch mode on the watch schedule. The plan only
lists the commands; the deployer runs them.

Ingress follows the access mode. In group mode Cloud Run itself
authenticates every request, through IAP or the run.invoker role, so
unauthenticated invocation is refused. In user mode the MCP client
holds a token the server issued, not a Google identity token, so
Cloud Run cannot verify it: the service must allow unauthenticated
invocation, and the app validates its own token before any work.
max instances bound what such public ingress can cost. Service mode
runs every caller as one account and is never deployed.

Grants follow the same split. Behind IAP, the IAP service agent may
invoke the service and each configured group may pass IAP; with
run.invoker alone, each group may invoke the service. User mode
grants people nothing, because the app validates its own tokens.
In every mode the Scheduler's account may run the job with its
arguments overridden, which run.invoker does not allow: it holds
run.jobsExecutorWithOverrides on the job. The Scheduler calls the
Cloud Run Admin API with an OAuth token, as Google APIs require.

The service and the job run as different accounts. The server's
account answers questions as each caller's own credentials, so it
keeps no data roles of its own. The job's account, the worker, reads
the sources, pushes the bundle's watch branch and writes evaluation
output to Cloud Storage, so the data roles are granted to it alone,
outside this plan.

For example:

    >>> from groundwork.release import plan
    >>> release = plan.Release(
    ...     project="acme", region="us-central1", service="groundwork",
    ...     job="groundwork-job",
    ...     image="us-docker.pkg.dev/acme/images/groundwork",
    ...     account="server@acme.iam.gserviceaccount.com",
    ...     commit="0123abc", config="c0ffee42", mode="user", auth="oauth",
    ...     scheduler="scheduler@acme.iam.gserviceaccount.com",
    ...     worker="worker@acme.iam.gserviceaccount.com")
    >>> release.tag
    'us-docker.pkg.dev/acme/images/groundwork:0123abc'
    >>> [step.name for step in release.steps()][3:]
    ['job', 'grant scheduler', 'trigger default']
    >>> "--allow-unauthenticated" in release.commands()[2]
    True
    >>> release.commands()[3][8]
    '--service-account=worker@acme.iam.gserviceaccount.com'
"""

import dataclasses
import json
import re
from collections.abc import Mapping

from groundwork.core import errors
from groundwork.release import gate

NAME = re.compile(r"^[a-z]([-a-z0-9]{0,47}[a-z0-9])?$")
REVISION = re.compile(r"^[a-z]([-a-z0-9]{0,61}[a-z0-9])?$")
WORD = re.compile(r"^[a-z]+$")
CRON = re.compile(r"^\S+( \S+){4}$")
MODES = ("watch", "evaluate", "extract")
DEFAULT = "default"
EVERY = {
    "hourly": "0 * * * *",
    "daily": "0 0 * * *",
    "weekly": "0 0 * * 1",
}
AUTHS = {"user": ("oauth",), "group": ("iap", "invoker")}
API = "https://run.googleapis.com/v2/projects/{}/locations/{}/jobs/{}:run"
AGENT = "serviceAccount:service-{}@gcp-sa-iap.iam.gserviceaccount.com"
INVOKER = "--role=roles/run.invoker"
ACCESSOR = "--role=roles/iap.httpsResourceAccessor"
EXECUTOR = "--role=roles/run.jobsExecutorWithOverrides"
PLATFORM = "linux/amd64"
NUMBER = re.compile(r"^[0-9]+$")


def cron(schedule: str) -> str:
    """Translates a watch schedule into a cron expression.

    Args:
        schedule: "hourly", "daily", "weekly" or a five-field cron
            expression.

    Returns:
        The cron expression, in UTC.

    Raises:
        groundwork.core.errors.Invalid: The schedule is neither.
    """
    if schedule in EVERY:
        return EVERY[schedule]
    if CRON.match(schedule):
        return schedule
    raise errors.Invalid(f"{schedule!r} is not a schedule or cron line")


def require(
    mode: str, auth: str, groups: tuple[str, ...], number: str
) -> None:
    """Checks that an access mode may deploy as configured.

    Args:
        mode: The access mode.
        auth: How callers are authenticated.
        groups: The groups granted access in group mode.
        number: The project number, which IAP's service agent needs.

    Raises:
        groundwork.core.errors.Invalid: The mode is "service" or
            unknown, the auth does not fit the mode, user mode names
            groups, group mode names none or a malformed one, or IAP
            lacks the project number.
    """
    if mode == "service":
        raise errors.Invalid("deploy refuses access mode service")
    if mode not in AUTHS:
        raise errors.Invalid(f"unknown access mode {mode!r}")
    if auth not in AUTHS[mode]:
        allowed = " or ".join(AUTHS[mode])
        raise errors.Invalid(f"{mode} mode needs auth {allowed}")
    if mode == "user":
        if groups:
            raise errors.Invalid("user mode grants no groups")
        return
    if not groups or any("@" not in group for group in groups):
        raise errors.Invalid("group mode needs group emails to grant")
    if auth == "iap" and not NUMBER.match(number):
        raise errors.Invalid("IAP needs the project number")


@dataclasses.dataclass(frozen=True, slots=True)
class Step:
    """One command of a release, named for the deploy log.

    Attributes:
        name: The step's name, such as "build" or "service".
        argv: The command, one argument per element.
    """

    name: str
    argv: tuple[str, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Release:
    """One release: where it runs, as whom, and what it pins.

    Attributes:
        project: The Google Cloud project.
        region: The region of the service, the job and the triggers.
        service: The Cloud Run service's name.
        job: The Cloud Run job's name.
        image: The image repository, untagged; the commit tags it.
        account: The service account the service runs as. It holds
            no data roles: the server reads data only as each caller.
        commit: The bundle commit baked into the image.
        config: The hash of the configuration the release runs with.
        mode: The access mode, "user" or "group".
        auth: How callers are authenticated: "oauth" in user mode,
            "iap" or "invoker" in group mode.
        scheduler: The service account Cloud Scheduler runs the job
            as; it is granted run.jobsExecutorWithOverrides on the
            job, since each trigger overrides the job's arguments.
        bundle: The bundle folder in the build context.
        instances: The most instances the service may scale to.
        schedule: The watch schedule, by source name, with "default"
            for every other source.
        first: True when the triggers do not exist yet.
        number: The project number, for IAP's service agent.
        groups: The group emails granted access in group mode.
        worker: The service account the job runs as, distinct from
            account; the data roles the job needs are granted to it.
            Required: a release without one is refused.
    """

    project: str
    region: str
    service: str
    job: str
    image: str
    account: str
    commit: str
    config: str
    mode: str
    auth: str
    scheduler: str
    bundle: str = "bundle"
    instances: int = 10
    schedule: Mapping[str, str] = dataclasses.field(
        default_factory=lambda: {DEFAULT: "daily"}
    )
    first: bool = True
    number: str = ""
    groups: tuple[str, ...] = ()
    worker: str = ""

    def __post_init__(self) -> None:
        """Validates the release before any command is listed.

        Raises:
            groundwork.core.errors.Invalid: The mode is "service" or
                unknown, the auth, groups or number do not fit the
                mode, or a name, the commit, the hash, the image, an
                account, the instances or a schedule is malformed, or
                the worker is missing or is the server's account.
        """
        require(self.mode, self.auth, self.groups, self.number)
        for name in (self.service, self.job):
            if not NAME.match(name):
                raise errors.Invalid(f"{name!r} is not a Cloud Run name")
        if not gate.COMMIT.match(self.commit):
            raise errors.Invalid(f"{self.commit!r} is not a bundle commit")
        if not gate.HASH.match(self.config):
            raise errors.Invalid(f"{self.config!r} is not a config hash")
        if not self.project or not self.region or not self.bundle:
            raise errors.Invalid("a release needs a project, region, bundle")
        if not self.image or ":" in self.image.rsplit("/", 1)[-1]:
            raise errors.Invalid(f"{self.image!r} must be an untagged image")
        for account in (self.account, self.scheduler, self.worker):
            if "@" not in account:
                raise errors.Invalid(f"{account!r} is not an account")
        if self.worker == self.account:
            raise errors.Invalid("the job's worker must not be the server")
        if self.instances < 1:
            raise errors.Invalid("a release needs at least one instance")
        for source, schedule in self.schedule.items():
            if not WORD.match(source):
                raise errors.Invalid(f"{source!r} is not a source name")
            cron(schedule)

    @property
    def tag(self) -> str:
        """The image reference, tagged with the bundle commit."""
        return f"{self.image}:{self.commit}"

    @property
    def labels(self) -> str:
        """The labels that record the commit and the config hash."""
        return f"commit={self.commit},config={self.config}"

    def place(self) -> list[str]:
        """Lists the flags that place a Cloud Run command.

        Returns:
            The project and region flags.
        """
        return [f"--project={self.project}", f"--region={self.region}"]

    def build(self) -> list[Step]:
        """Lists the commands that build and push the image.

        The build bakes the bundle folder in through the BUNDLE build
        argument and records the commit through COMMIT. It targets
        linux/amd64, the only platform Cloud Run runs, whatever the
        machine that builds.

        Returns:
            The build and push steps.
        """
        return [
            Step(
                "build",
                (
                    "docker",
                    "build",
                    f"--platform={PLATFORM}",
                    f"--build-arg=BUNDLE={self.bundle}",
                    f"--build-arg=COMMIT={self.commit}",
                    f"--tag={self.tag}",
                    ".",
                ),
            ),
            Step("push", ("docker", "push", self.tag)),
        ]

    def ingress(self) -> list[str]:
        """Lists the flags that decide who may invoke the service.

        Group mode refuses unauthenticated invocation, so Cloud Run
        admits only callers IAP or run.invoker let through. User mode
        allows it, because callers carry the server's own tokens,
        which Cloud Run cannot verify and the app validates itself.

        Returns:
            The ingress and authentication flags.
        """
        if self.mode == "user":
            return ["--ingress=all", "--allow-unauthenticated"]
        flags = ["--ingress=all", "--no-allow-unauthenticated"]
        if self.auth == "iap":
            flags.append("--iap")
        return flags

    def deploy(self) -> Step:
        """Gives the command that deploys the service.

        Returns:
            The service step. The image's default arguments serve.
        """
        return Step(
            "service",
            (
                "gcloud",
                "run",
                "deploy",
                self.service,
                *self.place(),
                f"--image={self.tag}",
                f"--service-account={self.account}",
                f"--max-instances={self.instances}",
                f"--labels={self.labels}",
                *self.ingress(),
                "--quiet",
            ),
        )

    def define(self) -> Step:
        """Gives the command that creates or updates the job.

        The job runs the same image in watch mode by default; each
        execution may override the arguments to select another mode.
        It runs as the worker, not as the server's account.

        Returns:
            The job step.
        """
        return Step(
            "job",
            (
                "gcloud",
                "run",
                "jobs",
                "deploy",
                self.job,
                *self.place(),
                f"--image={self.tag}",
                f"--service-account={self.worker}",
                f"--labels={self.labels}",
                "--args=watch",
                "--quiet",
            ),
        )

    def grant(self, name: str, command: tuple[str, ...]) -> Step:
        """Names a policy binding command as a grant step.

        Args:
            name: Whom the grant is for.
            command: The add-iam-policy-binding command, without the
                trailing --quiet.

        Returns:
            The grant step.
        """
        return Step(f"grant {name}", (*command, "--quiet"))

    def grants(self) -> list[Step]:
        """Lists the grants that let callers and Scheduler in.

        Behind IAP, the IAP service agent may invoke the service and
        each group may pass IAP. With run.invoker alone, each group
        may invoke the service. User mode grants people nothing: the
        service admits everyone and the app validates its own tokens.
        In every mode, the Scheduler's account may run the job with
        overridden arguments, which run.invoker alone does not allow.

        Returns:
            The grant steps, in that order.
        """
        service = ("gcloud", "run", "services", "add-iam-policy-binding")
        steps = []
        if self.auth == "iap":
            steps.append(
                self.grant(
                    "iap",
                    (
                        *service,
                        self.service,
                        *self.place(),
                        f"--member={AGENT.format(self.number)}",
                        INVOKER,
                    ),
                )
            )
        for group in self.groups:
            command: tuple[str, ...]
            if self.auth == "iap":
                command = (
                    "gcloud",
                    "iap",
                    "web",
                    "add-iam-policy-binding",
                    f"--project={self.project}",
                    f"--region={self.region}",
                    "--resource-type=cloud-run",
                    f"--service={self.service}",
                    f"--member=group:{group}",
                    ACCESSOR,
                )
            else:
                command = (
                    *service,
                    self.service,
                    *self.place(),
                    f"--member=group:{group}",
                    INVOKER,
                )
            steps.append(self.grant(group, command))
        job = ("gcloud", "run", "jobs", "add-iam-policy-binding", self.job)
        member = f"--member=serviceAccount:{self.scheduler}"
        steps.append(
            self.grant("scheduler", (*job, *self.place(), member, EXECUTOR))
        )
        return steps

    def trigger(self, source: str, schedule: str) -> Step:
        """Gives the command that schedules a source's watch.

        The trigger POSTs to the Cloud Run Admin API's v2 jobs run
        method with an OAuth token for the Scheduler's account, since
        a googleapis.com target takes OAuth, not OIDC. The body
        overrides the job's arguments: "watch" for the default
        schedule and "watch <source>" for a named source.

        Args:
            source: The source name, or "default".
            schedule: The watch schedule.

        Returns:
            The trigger step: create on the first release, update on
            later ones.

        Raises:
            groundwork.core.errors.Invalid: The schedule is malformed.
        """
        args = ["watch"] if source == DEFAULT else ["watch", source]
        body = {"overrides": {"containerOverrides": [{"args": args}]}}
        message = json.dumps(body, separators=(",", ":"))
        verb = "create" if self.first else "update"
        header = "--headers" if self.first else "--update-headers"
        return Step(
            f"trigger {source}",
            (
                "gcloud",
                "scheduler",
                "jobs",
                verb,
                "http",
                f"{self.job}-watch-{source}",
                f"--project={self.project}",
                f"--location={self.region}",
                f"--schedule={cron(schedule)}",
                "--time-zone=Etc/UTC",
                f"--uri={API.format(self.project, self.region, self.job)}",
                "--http-method=POST",
                f"{header}=Content-Type=application/json",
                f"--message-body={message}",
                f"--oauth-service-account-email={self.scheduler}",
                "--quiet",
            ),
        )

    def steps(self) -> list[Step]:
        """Lists every step of the release, in the order to run them.

        Returns:
            Build, push, the service, the job, the grants, then one
            trigger per scheduled source in name order.
        """
        triggers = [
            self.trigger(source, self.schedule[source])
            for source in sorted(self.schedule)
        ]
        return [
            *self.build(),
            self.deploy(),
            self.define(),
            *self.grants(),
            *triggers,
        ]

    def commands(self) -> list[list[str]]:
        """Lists the exact commands of the release without running any.

        Returns:
            One argument list per step, in order.
        """
        return [list(step.argv) for step in self.steps()]

    def execute(self, mode: str) -> list[str]:
        """Gives the command that runs the job once in a mode.

        Args:
            mode: "watch", "evaluate" or "extract".

        Returns:
            The command, which waits for the execution to finish.

        Raises:
            groundwork.core.errors.Invalid: The mode is unknown.
        """
        if mode not in MODES:
            raise errors.Invalid(f"the job has no mode {mode!r}")
        return [
            "gcloud",
            "run",
            "jobs",
            "execute",
            self.job,
            *self.place(),
            f"--args={mode}",
            "--wait",
        ]

    def traffic(self, revision: str) -> list[str]:
        """Gives the command that sends all traffic to one revision.

        Args:
            revision: The revision to restore.

        Returns:
            The command. The job keeps its image until the next
            release.

        Raises:
            groundwork.core.errors.Invalid: The revision is malformed.
        """
        if not REVISION.match(revision) or not revision.startswith(
            f"{self.service}-"
        ):
            raise errors.Invalid(f"{revision!r} is no {self.service} revision")
        return [
            "gcloud",
            "run",
            "services",
            "update-traffic",
            self.service,
            *self.place(),
            f"--to-revisions={revision}=100",
            "--quiet",
        ]

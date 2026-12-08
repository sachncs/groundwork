# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: a release lists the exact commands that ship it."""

import dataclasses

import pytest

from groundwork.core import errors
from groundwork.release import plan
from tests.release import sample

IMAGE = "us-docker.pkg.dev/acme/images/groundwork:0123abc"
ACCOUNT = "server@acme.iam.gserviceaccount.com"
LABELS = "--labels=commit=0123abc,config=c0ffee42"
PLACE = ["--project=acme", "--region=us-central1"]
INVOKER = "--role=roles/run.invoker"
EXECUTOR = "--role=roles/run.jobsExecutorWithOverrides"
SCHEDULED = [
    "gcloud",
    "run",
    "jobs",
    "add-iam-policy-binding",
    "groundwork-job",
    *PLACE,
    f"--member=serviceAccount:{sample.SCHEDULER}",
    EXECUTOR,
    "--quiet",
]
URI = (
    "--uri=https://run.googleapis.com/v2/projects/acme/locations/"
    "us-central1/jobs/groundwork-job:run"
)


def head(ingress: list[str]) -> list[list[str]]:
    """Lists the build, push, service and job commands of a release.

    Args:
        ingress: The service's ingress flags.

    Returns:
        The four commands every release starts with.
    """
    return [
        [
            "docker",
            "build",
            "--platform=linux/amd64",
            "--build-arg=BUNDLE=bundle",
            "--build-arg=COMMIT=0123abc",
            f"--tag={IMAGE}",
            ".",
        ],
        ["docker", "push", IMAGE],
        [
            "gcloud",
            "run",
            "deploy",
            "groundwork",
            *PLACE,
            f"--image={IMAGE}",
            f"--service-account={ACCOUNT}",
            "--max-instances=10",
            LABELS,
            *ingress,
            "--quiet",
        ],
        [
            "gcloud",
            "run",
            "jobs",
            "deploy",
            "groundwork-job",
            *PLACE,
            f"--image={IMAGE}",
            f"--service-account={sample.WORKER}",
            LABELS,
            "--args=watch",
            "--quiet",
        ],
    ]


def trigger(verb: str, header: str, source: str, cron: str) -> list[str]:
    """Builds the expected trigger command for one source.

    Args:
        verb: "create" or "update".
        header: The headers flag that verb takes.
        source: The source name, or "default".
        cron: The expected cron line.

    Returns:
        The command.
    """
    args = '"watch"' if source == "default" else f'"watch","{source}"'
    return [
        "gcloud",
        "scheduler",
        "jobs",
        verb,
        "http",
        f"groundwork-job-watch-{source}",
        "--project=acme",
        "--location=us-central1",
        f"--schedule={cron}",
        "--time-zone=Etc/UTC",
        URI,
        "--http-method=POST",
        f"{header}=Content-Type=application/json",
        '--message-body={"overrides":{"containerOverrides":[{"args":['
        + args
        + "]}]}}",
        f"--oauth-service-account-email={sample.SCHEDULER}",
        "--quiet",
    ]


def test_user() -> None:
    """User mode allows unauthenticated calls and grants people none."""
    commands = sample.release().commands()
    assert commands == head(["--ingress=all", "--allow-unauthenticated"]) + [
        SCHEDULED,
        trigger("create", "--headers", "default", "0 0 * * *"),
    ]


def test_iap() -> None:
    """Behind IAP, the agent invokes and each group passes IAP."""
    release = sample.release("group", "iap")
    commands = release.commands()
    assert commands[:4] == head(
        ["--ingress=all", "--no-allow-unauthenticated", "--iap"]
    )
    assert commands[4:] == [
        [
            "gcloud",
            "run",
            "services",
            "add-iam-policy-binding",
            "groundwork",
            *PLACE,
            "--member=serviceAccount:service-123456789012"
            "@gcp-sa-iap.iam.gserviceaccount.com",
            INVOKER,
            "--quiet",
        ],
        [
            "gcloud",
            "iap",
            "web",
            "add-iam-policy-binding",
            "--project=acme",
            "--region=us-central1",
            "--resource-type=cloud-run",
            "--service=groundwork",
            f"--member=group:{sample.GROUP}",
            "--role=roles/iap.httpsResourceAccessor",
            "--quiet",
        ],
        SCHEDULED,
        trigger("create", "--headers", "default", "0 0 * * *"),
    ]
    assert [step.name for step in release.steps()][4:7] == [
        "grant iap",
        f"grant {sample.GROUP}",
        "grant scheduler",
    ]


def test_invoker() -> None:
    """With run.invoker alone, each group may invoke the service."""
    commands = sample.release("group", "invoker").commands()
    assert commands[:4] == head(
        ["--ingress=all", "--no-allow-unauthenticated"]
    )
    assert commands[4:] == [
        [
            "gcloud",
            "run",
            "services",
            "add-iam-policy-binding",
            "groundwork",
            *PLACE,
            f"--member=group:{sample.GROUP}",
            INVOKER,
            "--quiet",
        ],
        SCHEDULED,
        trigger("create", "--headers", "default", "0 0 * * *"),
    ]


def test_service() -> None:
    """Service mode is never deployed."""
    with pytest.raises(errors.Invalid, match="service"):
        sample.release("service", "oauth")


def test_schedule() -> None:
    """Each scheduled source gets a trigger; later releases update."""
    release = dataclasses.replace(
        sample.release(),
        schedule={"default": "daily", "warehouse": "*/15 * * * *"},
        first=False,
    )
    commands = release.commands()
    assert commands[5:] == [
        trigger("update", "--update-headers", "default", "0 0 * * *"),
        trigger("update", "--update-headers", "warehouse", "*/15 * * * *"),
    ]
    assert [step.name for step in release.steps()][5:] == [
        "trigger default",
        "trigger warehouse",
    ]


def test_cron() -> None:
    """Watch schedules translate to cron lines, or are refused."""
    assert plan.cron("hourly") == "0 * * * *"
    assert plan.cron("weekly") == "0 0 * * 1"
    assert plan.cron("5 4 * * *") == "5 4 * * *"
    with pytest.raises(errors.Invalid):
        plan.cron("fortnightly")


def test_execute() -> None:
    """The job runs once in a mode its arguments select."""
    release = sample.release()
    for mode in plan.MODES:
        assert release.execute(mode) == [
            "gcloud",
            "run",
            "jobs",
            "execute",
            "groundwork-job",
            *PLACE,
            f"--args={mode}",
            "--wait",
        ]
    with pytest.raises(errors.Invalid):
        release.execute("serve")


@pytest.mark.parametrize(
    "change",
    [
        {"mode": "public"},
        {"auth": "iap"},
        {"mode": "group", "auth": "oauth"},
        {"service": "Groundwork"},
        {"job": "job_one"},
        {"commit": "main"},
        {"config": ""},
        {"project": ""},
        {"image": "us-docker.pkg.dev/acme/images/groundwork:latest"},
        {"image": ""},
        {"account": "server"},
        {"scheduler": ""},
        {"worker": "worker"},
        {"worker": ""},
        {"worker": ACCOUNT},
        {"groups": ("analysts@acme.com",)},
        {"mode": "group", "auth": "invoker"},
        {"mode": "group", "auth": "invoker", "groups": ("analysts",)},
        {"mode": "group", "auth": "iap", "groups": ("a@acme.com",)},
        {"instances": 0},
        {"schedule": {"two words": "daily"}},
        {"schedule": {"default": "often"}},
    ],
)
def test_invalid(change: dict[str, object]) -> None:
    """A malformed release is refused before any command is listed.

    Args:
        change: The fields that break the release.
    """
    fields = {
        field.name: getattr(sample.release(), field.name)
        for field in dataclasses.fields(plan.Release)
    }
    fields.update(change)
    with pytest.raises(errors.Invalid):
        plan.Release(**fields)


def test_worker() -> None:
    """The job runs as the worker, the service as the server's account.

    Nothing falls back to the server's account: a release without a
    worker, or with the server's account as its worker, is refused.
    """
    service, job = sample.release().commands()[2:4]
    assert f"--service-account={ACCOUNT}" in service
    assert f"--service-account={sample.WORKER}" in job
    assert f"--service-account={ACCOUNT}" not in job
    for worker in ("", ACCOUNT):
        with pytest.raises(errors.Invalid):
            dataclasses.replace(sample.release(), worker=worker)


def test_traffic() -> None:
    """Rollback sends all traffic to one revision of the service."""
    release = sample.release()
    assert release.traffic("groundwork-00042-abc") == [
        "gcloud",
        "run",
        "services",
        "update-traffic",
        "groundwork",
        *PLACE,
        "--to-revisions=groundwork-00042-abc=100",
        "--quiet",
    ]
    for revision in ("other-00042-abc", "groundwork-00042-ABC", ""):
        with pytest.raises(errors.Invalid):
            release.traffic(revision)


def test_traits() -> None:
    """The tag and labels pin the commit and the config hash."""
    release = sample.release()
    assert release.tag == IMAGE
    assert release.labels == "commit=0123abc,config=c0ffee42"


@pytest.mark.parametrize(
    "access", [("user", "oauth"), ("group", "iap"), ("group", "invoker")]
)
def test_track(access: tuple[str, str]) -> None:
    """Every gcloud command is on the GA track, and triggers use OAuth.

    Args:
        access: The access mode and auth of the release.
    """
    release = sample.release(*access)
    commands = release.commands() + [
        release.execute("watch"),
        release.traffic("groundwork-00042-abc"),
    ]
    for command in commands:
        assert command[1] not in ("alpha", "beta")
        assert not any(arg.startswith("--oidc-") for arg in command)

# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: a reconcile's edits leave the container on a dated branch."""

import datetime
import pathlib
import subprocess
import tempfile
from typing import Any

import pytest

from groundwork.core import errors
from groundwork.watch import publish
from groundwork.watch import watcher

DATE = datetime.date(2026, 12, 1)
BRANCH = "watch-2026-12-01"
SHA = "0123abc"
TARGET = f"refs/heads/{BRANCH}:refs/heads/{BRANCH}"
IDENTITY = ["-c", publish.NAME, "-c", publish.EMAIL]


class Git:
    """A runner that records each command and answers rev-parse.

    Attributes:
        seen: Every command run, in order.
        failing: The Git subcommand that fails, if any.
    """

    def __init__(self, failing: str = "") -> None:
        """Creates the runner.

        Args:
            failing: The Git subcommand that fails, if any.
        """
        self.seen: list[list[str]] = []
        self.failing = failing

    def __call__(self, argv: list[str]) -> str:
        """Records a command.

        Args:
            argv: The command.

        Returns:
            The commit for rev-parse, otherwise nothing.

        Raises:
            groundwork.core.errors.Error: The command is the failing
                subcommand.
        """
        self.seen.append(argv)
        if self.failing and self.failing in argv:
            raise errors.Error(f"{self.failing} failed")
        return SHA + "\n" if "rev-parse" in argv else ""


def report(
    facts: tuple[str, ...] = ("sales/orders",),
    proposals: tuple[str, ...] = (),
) -> watcher.Report:
    """Builds a reconcile's report.

    Args:
        facts: The concepts written.
        proposals: The review lane's proposals.

    Returns:
        The report, with no changes or dependents listed.
    """
    return watcher.Report(
        changes=(), facts=facts, proposals=proposals, dependents=()
    )


def expected(root: pathlib.Path, subject: str, body: str) -> list[list[str]]:
    """Lists the exact commands one publish runs.

    Args:
        root: The bundle folder.
        subject: The commit's subject line.
        body: The commit's body.

    Returns:
        Checkout, add, commit, rev-parse and push.
    """
    git = ["git", "-C", str(root)]
    return [
        [*git, "checkout", "-b", BRANCH],
        [*git, "add", "--all", "--", "."],
        [*git, *IDENTITY, "commit", "--message", subject, "--message", body],
        [*git, "rev-parse", "HEAD"],
        [*git, "push", "origin", TARGET],
    ]


def test_facts() -> None:
    """Fact-lane edits are committed on a dated branch and pushed."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        git = Git()
        push = publish.Publisher(git, "origin").publish(root, report(), DATE)
        assert push == publish.Push(BRANCH, SHA, review=False)
        assert git.seen == expected(
            root,
            "Reconcile the bundle on 2026-12-01: 1 facts, 0 proposals",
            "Fact-lane edits written by the watcher:\n- sales/orders",
        )
        assert not root.joinpath(*publish.REVIEW).exists()


def test_review() -> None:
    """Proposals are written to REVIEW.md inside the same commit."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        git = Git()
        proposals = ("renamed: warehouse/acme.orders (sales/orders): x.",)
        push = publish.Publisher(git, "origin").publish(
            root, report((), proposals), DATE
        )
        assert push is not None and push.review
        assert git.seen == expected(
            root,
            "Reconcile the bundle on 2026-12-01: 0 facts, 1 proposals",
            "The watcher wrote no fact-lane edits.\n\n"
            "Proposals for review are in .groundwork/REVIEW.md.",
        )
        text = root.joinpath(*publish.REVIEW).read_text(encoding="utf-8")
        assert text.startswith(f"# Review: {BRANCH}\n")
        assert f"- {proposals[0]}\n" in text


def test_stale() -> None:
    """An old REVIEW.md is removed when there are no proposals."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        file = root.joinpath(*publish.REVIEW)
        file.parent.mkdir()
        file.write_text("# Review: old\n", encoding="utf-8")
        publish.Publisher(Git(), "origin").publish(root, report(), DATE)
        assert not file.exists()


def test_quiet() -> None:
    """Nothing runs when the reconcile wrote and proposed nothing."""
    git = Git()
    assert (
        publish.Publisher(git, "origin").publish(
            pathlib.Path("."), report(()), DATE
        )
        is None
    )
    assert not git.seen


def test_long() -> None:
    """The body lists at most twenty concepts, then counts the rest."""
    facts = tuple(f"sales/t{index}" for index in range(25))
    subject, body = publish.message(report(facts), DATE)
    assert subject.endswith("25 facts, 0 proposals")
    assert body.count("\n- sales/") == 20
    assert body.endswith("- and 5 more")


@pytest.mark.parametrize("branch", ["main", "master", "HEAD:main", "-f", ""])
def test_main(branch: str) -> None:
    """The publisher never pushes to main, master or a refspec.

    Args:
        branch: The refused branch prefix.
    """
    with pytest.raises(errors.Invalid):
        publish.Publisher(Git(), "origin", branch)
    with pytest.raises(errors.Invalid, match="never pushes to main"):
        publish.guard("main")


def test_remote() -> None:
    """An empty remote or one that looks like a flag is refused."""
    for remote in ("", "--force"):
        with pytest.raises(errors.Invalid):
            publish.Publisher(Git(), remote)


def test_failure() -> None:
    """A failed push surfaces as an error, after the commit."""
    with tempfile.TemporaryDirectory() as folder:
        git = Git("push")
        with pytest.raises(errors.Error, match="push failed"):
            publish.Publisher(git, "origin").publish(
                pathlib.Path(folder), report(), DATE
            )
        assert [argv[3] for argv in git.seen][-2:] == ["rev-parse", "push"]


def test_garbled() -> None:
    """A rev-parse that prints no commit stops before the push."""
    with tempfile.TemporaryDirectory() as folder:
        seen: list[list[str]] = []

        def run(argv: list[str]) -> str:
            """Records a command and prints nothing.

            Args:
                argv: The command.

            Returns:
                Nothing.
            """
            seen.append(argv)
            return ""

        with pytest.raises(errors.Error, match="no commit"):
            publish.Publisher(run, "origin").publish(
                pathlib.Path(folder), report(), DATE
            )
        assert "push" not in seen[-1]


def test_execute(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real runner returns output and raises on failure.

    Args:
        monkeypatch: Replaces subprocess.run.
    """
    codes = iter([0, 1])

    def fake(argv: list[str], **options: Any) -> Any:
        """Answers with the next scripted exit code.

        Args:
            argv: The command.
            **options: The subprocess options.

        Returns:
            A finished process.
        """
        del options
        return subprocess.CompletedProcess(argv, next(codes), "out", "bad")

    monkeypatch.setattr(subprocess, "run", fake)
    assert publish.execute(["git", "status"]) == "out"
    with pytest.raises(errors.Error, match="exit 1 from git status: bad"):
        publish.execute(["git", "status"])


def test_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A program that cannot start is an error, not a crash.

    Args:
        monkeypatch: Replaces subprocess.run.
    """

    def absent(argv: list[str], **options: Any) -> Any:
        """Fails to start.

        Args:
            argv: The command.
            **options: The subprocess options.

        Raises:
            OSError: Always.
        """
        del argv, options
        raise OSError("no git")

    monkeypatch.setattr(subprocess, "run", absent)
    with pytest.raises(errors.Error, match="cannot run git"):
        publish.execute(["git", "status"])


def test_real() -> None:
    """Against a real repository, the branch is committed and pushed."""
    with tempfile.TemporaryDirectory() as folder:
        home = pathlib.Path(folder)
        remote, root = home / "remote.git", home / "clone"
        publish.execute(["git", "init", "--bare", "-q", str(remote)])
        publish.execute(["git", "init", "-q", str(root)])
        (root / "log.md").write_text("# Log\n", encoding="utf-8")
        publish.execute(["git", "-C", str(root), "add", "."])
        publish.execute(
            ["git", "-C", str(root), *IDENTITY, "commit", "-qm", "start"]
        )
        (root / "log.md").write_text("# Log\n\nReconciled.\n")
        push = publish.Publisher(publish.execute, str(remote)).publish(
            root, report((), ("added: x.",)), DATE
        )
        assert push is not None
        heads = publish.execute(
            ["git", "-C", str(remote), "branch", "--list"]
        ).split()
        assert heads == [BRANCH]
        shown = publish.execute(
            ["git", "-C", str(remote), "show", "--stat", push.commit]
        )
        assert "REVIEW.md" in shown and "log.md" in shown

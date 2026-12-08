# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Publish: taking a reconcile's edits out of the container to Git.

A watch job writes the fact lane's edits into the bundle copy inside
its container, which is lost when the task ends. The Publisher moves
them to a place people see: it checks out a branch named for the
reconcile's date, commits the edits with a message that counts them,
writes the review lane's proposals into .groundwork/REVIEW.md in the
same commit, and pushes the branch to the remote.

It never pushes to main or master, and it pushes only the one branch
it made, by its full name. Opening a pull request is not its job:
the push returns the branch, and a person or CI opens one from it.

Every command runs through an injected runner as a list of
arguments, so tests and dry runs never touch Git. The bundle folder
must lie inside a Git clone of the remote.

Typical use:

    >>> import datetime
    >>> import pathlib
    >>> import tempfile
    >>> from groundwork.watch import publish, watcher
    >>> seen = []
    >>> def run(argv):
    ...     seen.append(argv)
    ...     return "0123abc" if "rev-parse" in argv else ""
    >>> report = watcher.Report(changes=(), facts=("sales/orders",),
    ...                         proposals=(), dependents=())
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     push = publish.Publisher(run, "origin").publish(
    ...         pathlib.Path(folder), report, datetime.date(2026, 12, 1))
    >>> push.branch, push.commit
    ('watch-2026-12-01', '0123abc')
    >>> seen[-1][3:5]
    ['push', 'origin']
"""

import dataclasses
import datetime
import pathlib
import re
import shlex
import subprocess
from collections.abc import Callable, Sequence

from groundwork.core import errors
from groundwork.watch import watcher

PROTECTED = frozenset({"main", "master"})
PREFIX = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
REVIEW = (".groundwork", "REVIEW.md")
NAME = "user.name=Groundwork watch"
EMAIL = "user.email=watch@groundwork.invalid"
SHA = re.compile(r"^[0-9a-f]{7,64}$")
LISTED = 20

Run = Callable[[list[str]], str]


@dataclasses.dataclass(frozen=True, slots=True)
class Push:
    """What one publish pushed, for a person or CI to open a PR from.

    Attributes:
        branch: The branch pushed to the remote.
        commit: The commit at the branch's head.
        review: True when the commit holds a REVIEW.md of proposals.
    """

    branch: str
    commit: str
    review: bool


def execute(argv: list[str]) -> str:
    """Runs one command and returns what it printed.

    This is the runner the command line passes in production.

    Args:
        argv: The command, one argument per element.

    Returns:
        The command's standard output.

    Raises:
        groundwork.core.errors.Error: The command could not start or
            exited non-zero; the message holds its error output.
    """
    try:
        done = subprocess.run(
            argv, check=False, capture_output=True, text=True
        )
    except OSError as failure:
        raise errors.Error(f"cannot run {argv[0]}: {failure}") from failure
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()
        raise errors.Error(
            f"exit {done.returncode} from {shlex.join(argv)}: {detail}"
        )
    return done.stdout


def guard(branch: str) -> str:
    """Refuses a branch the publisher must never push to.

    Args:
        branch: The branch name.

    Returns:
        The name, when it is safe to push.

    Raises:
        groundwork.core.errors.Invalid: The branch is main or master,
            or is not a plain lowercase name, such as a refspec or a
            name that starts with a dash.
    """
    if branch in PROTECTED:
        raise errors.Invalid(f"watch never pushes to {branch}")
    if not PREFIX.match(branch):
        raise errors.Invalid(f"{branch!r} is not a plain branch name")
    return branch


def message(report: watcher.Report, date: datetime.date) -> list[str]:
    """Writes the commit message for one reconcile.

    Args:
        report: What the reconcile found and did.
        date: The reconcile's date.

    Returns:
        The subject line, then a body that lists the concepts written,
        at most twenty, and says where the proposals are.
    """
    subject = (
        f"Reconcile the bundle on {date.isoformat()}:"
        f" {len(report.facts)} facts, {len(report.proposals)} proposals"
    )
    lines = [f"- {path}" for path in report.facts[:LISTED]]
    hidden = len(report.facts) - LISTED
    if hidden > 0:
        lines.append(f"- and {hidden} more")
    body = "Fact-lane edits written by the watcher:\n" + "\n".join(lines)
    if not report.facts:
        body = "The watcher wrote no fact-lane edits."
    if report.proposals:
        body += "\n\nProposals for review are in .groundwork/REVIEW.md."
    return [subject, body]


def review(proposals: Sequence[str], branch: str, date: datetime.date) -> str:
    """Writes the REVIEW.md a person reads before merging.

    Args:
        proposals: The review lane's proposals.
        branch: The branch they are pushed on.
        date: The reconcile's date.

    Returns:
        The Markdown text: a heading, what to do, and one bullet per
        proposal.
    """
    lines = [
        f"# Review: {branch}",
        "",
        f"The reconcile on {date.isoformat()} found changes that need a"
        " person. None of them is applied. Fix or accept each one before"
        " this branch is merged.",
        "",
    ]
    lines += ["- " + " ".join(proposal.split()) for proposal in proposals]
    return "\n".join(lines) + "\n"


class Publisher:
    """Commits and pushes a reconcile's edits on a dated branch.

    Attributes:
        run: Runs one command and returns its output, raising
            groundwork.core.errors.Error when it fails.
        remote: The Git remote, by name or URL, pushed to.
        branch: The prefix of every branch; the date follows it.
    """

    def __init__(self, run: Run, remote: str, branch: str = "watch") -> None:
        """Prepares the publisher; nothing runs yet.

        Args:
            run: Runs one command, given as a list of arguments, and
                returns its output; it raises
                groundwork.core.errors.Error when the command fails.
                execute is the real one.
            remote: The Git remote, by name or URL.
            branch: The prefix of every branch name.

        Raises:
            groundwork.core.errors.Invalid: The remote is empty or
                starts with a dash, or the prefix is main, master or
                not a plain lowercase name.
        """
        if not remote or remote.startswith("-"):
            raise errors.Invalid(f"{remote!r} is not a Git remote")
        self.run = run
        self.remote = remote
        self.branch = guard(branch)

    def name(self, date: datetime.date) -> str:
        """Names the branch of one reconcile.

        Args:
            date: The reconcile's date.

        Returns:
            The prefix and the ISO date, such as "watch-2026-12-01".

        Raises:
            groundwork.core.errors.Invalid: The name is protected.
        """
        return guard(f"{self.branch}-{date.isoformat()}")

    def publish(
        self, root: pathlib.Path, report: watcher.Report, date: datetime.date
    ) -> Push | None:
        """Commits a reconcile's edits on a new branch and pushes it.

        Runs, in order: git checkout -b, git add of the bundle folder,
        git commit, git rev-parse HEAD and git push of that one
        branch. Before the add, it writes the proposals to
        .groundwork/REVIEW.md, or removes a REVIEW.md left from an
        earlier run when there are none. Nothing runs when the
        reconcile wrote nothing and proposed nothing. One branch is
        made per day, so a second publish on the same day fails at
        the push.

        Args:
            root: The bundle folder, inside a Git clone.
            report: What the reconcile found and did.
            date: The reconcile's date.

        Returns:
            The branch and commit pushed, or None when there was
            nothing to publish. No pull request is opened.

        Raises:
            groundwork.core.errors.Error: A Git command failed, or
                rev-parse did not print a commit.
        """
        if not report.facts and not report.proposals:
            return None
        branch = self.name(date)
        git = ["git", "-C", str(root)]
        self.run([*git, "checkout", "-b", branch])
        file = root.joinpath(*REVIEW)
        if report.proposals:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(
                review(report.proposals, branch, date),
                encoding="utf-8",
                newline="\n",
            )
        elif file.is_file():
            file.unlink()
        self.run([*git, "add", "--all", "--", "."])
        subject, body = message(report, date)
        identity = ["-c", NAME, "-c", EMAIL]
        self.run(
            [
                *git,
                *identity,
                "commit",
                "--message",
                subject,
                "--message",
                body,
            ]
        )
        commit = self.run([*git, "rev-parse", "HEAD"]).strip()
        if not SHA.match(commit):
            raise errors.Error(f"git printed no commit: {commit!r}")
        target = f"refs/heads/{branch}"
        self.run([*git, "push", self.remote, f"{target}:{target}"])
        return Push(branch, commit, bool(report.proposals))

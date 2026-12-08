# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the container image is built as the release expects."""

import json
import pathlib
import tempfile

from groundwork.release import plan
from tests.release import sample

ROOT = pathlib.Path(__file__).resolve().parents[2]
OWNER = "groundwork:groundwork"


def parse(text: str) -> list[tuple[str, str]]:
    """Reads a Dockerfile into its instructions.

    Comments and blank lines are dropped and continued lines joined.

    Args:
        text: The Dockerfile.

    Returns:
        Each instruction, upper-cased, with its arguments.
    """
    found: list[tuple[str, str]] = []
    pending = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        pending += stripped.removesuffix("\\").strip() + " "
        if stripped.endswith("\\"):
            continue
        word, _, rest = pending.strip().partition(" ")
        found.append((word.upper(), rest.strip()))
        pending = ""
    return found


def instructions() -> list[tuple[str, str]]:
    """Reads the repository's Dockerfile.

    Returns:
        Its instructions.
    """
    return parse((ROOT / "Dockerfile").read_text(encoding="utf-8"))


def test_parse() -> None:
    """The parser joins continued lines and drops comments."""
    with tempfile.TemporaryDirectory() as folder:
        file = pathlib.Path(folder) / "Dockerfile"
        file.write_text("# note\nFROM x\nENV A=1 \\\n    B=2\n")
        assert parse(file.read_text()) == [("FROM", "x"), ("ENV", "A=1 B=2")]


def test_header() -> None:
    """The Dockerfile starts with the license header."""
    first = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()[0]
    assert first == (
        "# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT"
    )


def test_base() -> None:
    """The image is built on slim Python 3.12 and installs uv."""
    found = instructions()
    assert found[0] == ("FROM", "python:3.12-slim")
    assert any(
        word == "COPY" and "astral-sh/uv" in rest for word, rest in found
    )


def test_sync() -> None:
    """Dependencies install from the lock file, without dev tools."""
    runs = [rest for word, rest in instructions() if word == "RUN"]
    assert "uv sync --frozen --no-dev" in runs


def test_user() -> None:
    """The image runs as a user other than root."""
    users = [rest for word, rest in instructions() if word == "USER"]
    assert users and users[-1] not in ("root", "0")


def test_entrypoint() -> None:
    """The image runs groundwork, serving unless the job overrides."""
    found = dict(instructions())
    assert json.loads(found["ENTRYPOINT"]) == ["groundwork"]
    assert json.loads(found["CMD"]) == ["serve"]


def test_bundle() -> None:
    """The bundle folder comes in through the BUNDLE build argument."""
    found = instructions()
    arguments = [rest.split("=")[0] for word, rest in found if word == "ARG"]
    assert "BUNDLE" in arguments and "COMMIT" in arguments
    assert ("COPY", f"--chown={OWNER} ${{BUNDLE}} /app/bundle") in found
    build = sample.release().commands()[0]
    assert "--build-arg=BUNDLE=bundle" in build
    assert plan.Release.__dataclass_fields__["bundle"].default == "bundle"


def test_writable() -> None:
    """The runtime user owns the bundle and the working directory.

    The user exists before the bundle is copied in with its ownership,
    any bundle the context copy brought is removed first, and the
    working directory and runs/ belong to the user, so watch can edit
    the bundle and evaluate can write its runs.
    """
    found = instructions()
    (user,) = [rest for word, rest in found if word == "USER"]
    (workdir,) = [rest for word, rest in found if word == "WORKDIR"]
    made = next(
        index
        for index, (word, rest) in enumerate(found)
        if word == "RUN" and "useradd" in rest and user in rest
    )
    step = found[made][1]
    assert "rm -rf /app/bundle" in step
    assert f"chown {OWNER} {workdir} {workdir}/runs" in step
    copied = found.index(("COPY", f"--chown={OWNER} ${{BUNDLE}} /app/bundle"))
    assert made < copied < found.index(("USER", user))
    assert OWNER == f"{user}:{user}" and workdir == "/app"


def test_git() -> None:
    """Git is installed, so a watch job can push its edits."""
    runs = [rest for word, rest in instructions() if word == "RUN"]
    assert any("apt-get install" in run and " git " in run for run in runs)


def test_ignore() -> None:
    """The build context leaves out the plan, tests, Git and caches."""
    lines = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for entry in (".venv", "plan/", "tests/", ".git", "**/__pycache__"):
        assert entry in lines

# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: every standard is enforced, so a breach fails CI.

The fixture file breaks each rule once. These tests run the real
tools on it and assert that each breach is reported.
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile

from tools.lint import names

ROOT = pathlib.Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "lint" / "fixtures" / "violations.py"
EXPECTED = frozenset(
    {
        "license-missing",
        "invalid-name",
        "disallowed-name",
        "missing-function-docstring",
        "staticmethod-used",
        "classmethod-not-constructor",
        "text-too-wide",
        "missing-param-doc",
        "missing-raises-doc",
        "too-many-statements",
    }
)


def reported() -> set[str]:
    """Runs pylint with the project configuration on the fixture.

    Returns:
        The symbols of every message pylint reported.
    """
    environment = dict(os.environ, PYTHONPATH=str(ROOT))
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pylint",
            "--rcfile=" + str(ROOT / ".pylintrc"),
            "--output-format=json",
            str(FIXTURE),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
        env=environment,
    )
    return {message["symbol"] for message in json.loads(result.stdout)}


def test_pylint() -> None:
    """Every rule pylint enforces flags its breach in the fixture."""
    missing = EXPECTED - reported()
    assert not missing, f"rules not enforced: {sorted(missing)}"


def test_names() -> None:
    """Two-word file names and YAML keys are reported."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        (root / "groundwork").mkdir()
        (root / "groundwork" / "twowords.py").write_text("")
        (root / "groundwork" / "two_words.py").write_text("")
        (root / "questions").mkdir()
        (root / "questions" / "plan.yaml").write_text("max_rows: 1\n")
        found = list(names.violations(root))
    assert any("two_words" in message for message in found)
    assert any("max_rows" in message for message in found)
    assert not any("twowords" in message for message in found)

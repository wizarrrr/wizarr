"""Tests for the workflows and the script that make a release (.github/)."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

GITHUB_DIR = Path(__file__).resolve().parents[1] / ".github"
CALVER_SCRIPT = GITHUB_DIR / "actions" / "calver-automation" / "action.sh"
BASH = shutil.which("bash")
GIT = shutil.which("git")

# Expressions that a "run:" script may contain. Only add a value that GitHub
# itself sets, never one that somebody can type.
ALLOWED_EXPRESSIONS = {"github.action_path"}


def _run_scripts(node):
    """Yield each "run:" script in a parsed workflow or action."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "run" and isinstance(value, str):
                yield value
            else:
                yield from _run_scripts(value)
    elif isinstance(node, list):
        for item in node:
            yield from _run_scripts(item)


def test_run_scripts_get_their_values_from_the_environment():
    # GitHub puts the value of an expression into the script before the shell
    # reads it. A title, a body, a branch name, a commit message, an input or
    # a step output must be data for the script, not a part of it.
    checked = 0
    found = []
    for path in sorted(GITHUB_DIR.rglob("*.y*ml")):
        for script in _run_scripts(yaml.safe_load(path.read_text(encoding="utf-8"))):
            checked += 1
            found += [
                f"{path.relative_to(GITHUB_DIR)}: {expression}"
                for expression in re.findall(r"\$\{\{\s*(.*?)\s*\}\}", script, re.S)
                if expression not in ALLOWED_EXPRESSIONS
            ]

    assert checked
    assert not found, (
        'Pass these values through "env:" and use "$NAME" in the script:\n'
        + "\n".join(found)
    )


# Oldest commit first. git log shows the newest commit first.
SUBJECTS = [
    r"-n",
    r"-e starts like an option",
    r"""docs: "double" and 'single' quotes""",
    r"fix: $(echo changed) and `echo changed`",
    r"feat: one\ntwo \x41 \\ \c end",
]

CHANGELOG = r"""## What's Changed

### 🚀 Features
- one\ntwo \x41 \\ \c end

### 🐛 Bug Fixes
- $(echo changed) and `echo changed`

### 📚 Documentation
- "double" and 'single' quotes

### 📝 Other Changes
- -e starts like an option
- -n


**Full Changelog**: https://github.com/wizarrrr/wizarr/commits/v2026.1.0
"""


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_changelog_shows_commit_subjects_as_they_are(tmp_path):
    # A new environment: a git hook sets GIT_DIR, and then the commits below
    # would go to this repository.
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "GITHUB_REPOSITORY": "wizarrrr/wizarr",
    }

    def run(*command):
        return subprocess.run(  # noqa: S603 - fixed commands
            command,
            cwd=tmp_path,
            env=env,
            check=True,
            capture_output=True,
            encoding="utf-8",
        ).stdout

    def calver(*command):
        script = 'source "$1"; shift; "$@"'
        return run(BASH, "-c", script, "bash", str(CALVER_SCRIPT), *command)

    run(GIT, "init", "--quiet")
    for subject in SUBJECTS:
        run(GIT, "commit", "--quiet", "--allow-empty", "-m", subject)

    assert calver("generate_changelog", "2026.1.0") == CHANGELOG

    commit_list = calver("generate_commit_summary").split("```\n")[1]
    assert [line.split(" ", 1)[1] for line in commit_list.splitlines()] == SUBJECTS[
        ::-1
    ]

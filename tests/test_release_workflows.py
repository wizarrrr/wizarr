"""Tests for the workflows and the script that make a release (.github/)."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

GITHUB_DIR = Path(__file__).resolve().parents[1] / ".github"
CALVER_SCRIPT = GITHUB_DIR / "actions" / "calver-automation" / "action.sh"
BASH = shutil.which("bash")
GIT = shutil.which("git")
JQ = shutil.which("jq")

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


@pytest.mark.parametrize(
    ("workflow", "job", "version"),
    [
        ("ci.yml", "docker-dev", "dev"),
        (
            "release.yml",
            "stable-release",
            "${{ steps.version.outputs.tag_name }}",
        ),
    ],
)
def test_image_has_the_labels_of_wizarr(workflow, job, version):
    # The image inherits the org.opencontainers.image labels of its uv base
    # image (GitHub #1479). docker/metadata-action writes the same 8 labels
    # with the data of this repository, and the highest tag is the version.
    path = GITHUB_DIR / "workflows" / workflow
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    actions = [step.get("uses", "").split("@")[0] for step in steps]
    build = steps[actions.index("docker/build-push-action")]

    assert build["with"].get("labels") == "${{ steps.meta.outputs.labels }}"
    before = actions[: actions.index("docker/build-push-action")]
    meta = steps[before.index("docker/metadata-action")]
    assert meta["id"] == "meta"
    assert meta["with"] == {"tags": f"type=raw,value={version}"}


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


def _run(cwd, *command, check=True, path=os.environ["PATH"], **env):
    # A new environment: a git hook sets GIT_DIR, and then the git commands of
    # a test would change this repository.
    return subprocess.run(  # noqa: S603 - fixed commands
        command,
        cwd=cwd,
        env={
            "PATH": path,
            "HOME": str(cwd),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
            "GITHUB_REPOSITORY": "wizarrrr/wizarr",
            **env,
        },
        check=check,
        capture_output=True,
        encoding="utf-8",
    )


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_changelog_shows_commit_subjects_as_they_are(tmp_path):
    def calver(*command):
        script = 'source "$1"; shift; "$@"'
        return _run(
            tmp_path, BASH, "-c", script, "bash", str(CALVER_SCRIPT), *command
        ).stdout

    _run(tmp_path, GIT, "init", "--quiet")
    for subject in SUBJECTS:
        _run(tmp_path, GIT, "commit", "--quiet", "--allow-empty", "-m", subject)

    assert calver("generate_changelog", "2026.1.0") == CHANGELOG

    commit_list = calver("generate_commit_summary").split("```\n")[1]
    assert [line.split(" ", 1)[1] for line in commit_list.splitlines()] == SUBJECTS[
        ::-1
    ]


# A "gh" that keeps the pull requests in a file. "pr list" has the filters of
# the real command, and "--search" finds words in the title and the text.
FAKE_GH = """#!{python}
import json, os, subprocess, sys
from pathlib import Path

state = Path(os.environ["FAKE_GH"])
data = json.loads(state.read_text())
command, args = sys.argv[1:3], sys.argv[3:]
number = args.pop(0) if command[1] == "edit" else None
options = dict(zip(args[::2], args[1::2], strict=True))
url = "https://github.com/wizarrrr/wizarr/pull/"

if command == ["pr", "list"]:
    if data["fail"] == "list":
        sys.exit("HTTP 502: Bad Gateway")
    if data["fail"] == "empty list":
        sys.exit()
    found = [
        {{key: pr[key] for key in options["--json"].split(",")}}
        for pr in data["prs"]
        if options.get("--head", pr["headRefName"]) == pr["headRefName"]
        and all(
            word in pr["title"] + pr["body"]
            for word in options.get("--search", "").split()
        )
    ]
    output = json.dumps(found[: int(options.get("--limit", 30))])
    if "--jq" in options:
        jq = ["jq", "-r", options["--jq"]]
        output = subprocess.run(jq, input=output, stdout=-1, text=True).stdout.strip()
    print(output)
elif command == ["pr", "edit"]:
    data["edited"].append(int(number))
    print(url + number)
elif command == ["pr", "create"]:
    if data["fail"] == "create":
        sys.exit("GraphQL: something went wrong")
    git = ["git", "branch", "--show-current"]
    branch = subprocess.run(git, stdout=-1, text=True).stdout.strip()
    data["created"].append(branch)
    pr = {{"number": 99, "headRefName": branch, "isCrossRepository": False}}
    data["prs"].insert(0, pr | {{"title": options["--title"], "body": ""}})
    print(url + "99")
else:
    sys.exit("unexpected command")
state.write_text(json.dumps(data))
"""

NEW_BRANCH = "release/v2027.1.0"
OLD_BRANCH = "release/v2026.12.3"


def _pr(number, branch, *, fork=False, title="Release v2027.1.0", body=""):
    return {
        "number": number,
        "headRefName": branch,
        "isCrossRepository": fork,
        "title": title,
        "body": body,
    }


@pytest.fixture(scope="module")
def fake_commands(tmp_path_factory):
    """A directory with commands for PATH. The date is always January 2027."""
    bin_dir = tmp_path_factory.mktemp("bin")
    for name, text in {
        "gh": FAKE_GH.format(python=sys.executable),
        "uv": "#!/bin/sh\n",
        "date": '#!/bin/sh\n[ "$1" = +%Y ] && echo 2027 || echo 1\n',
    }.items():
        (bin_dir / name).write_text(text, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    return bin_dir


@pytest.fixture
def run_calver(tmp_path, fake_commands):
    """Run action.sh in a repository where the next version is 2027.1.0."""
    if not (BASH and GIT and JQ):
        pytest.skip("needs bash, git and jq")

    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('version = "2026.12.2"\n')
    (repo / "package.json").write_text('{"version": "2026.12.2"}\n')
    (repo / "uv.lock").touch()
    _run(tmp_path, GIT, "init", "--quiet", "--bare", str(origin))
    _run(repo, GIT, "init", "--quiet")
    _run(repo, GIT, "checkout", "--quiet", "-b", "main")
    _run(repo, GIT, "remote", "add", "origin", str(origin))
    _run(repo, GIT, "add", ".")
    _run(repo, GIT, "commit", "--quiet", "-m", "feat: one")
    _run(repo, GIT, "push", "--quiet", "origin", "main")

    def run(prs, branch="main", fail=None):
        if branch != "main":
            _run(repo, GIT, "checkout", "--quiet", "-b", branch)
        files = {
            name: tmp_path / name
            for name in ("FAKE_GH", "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY")
        }
        state = {"prs": prs, "fail": fail, "edited": [], "created": []}
        files["FAKE_GH"].write_text(json.dumps(state))
        files["GITHUB_OUTPUT"].touch()
        files["GITHUB_STEP_SUMMARY"].touch()
        result = _run(
            repo,
            str(CALVER_SCRIPT),
            check=False,
            path=f"{fake_commands}{os.pathsep}{os.environ['PATH']}",
            DRY_RUN="false",
            **{name: str(path) for name, path in files.items()},
        )
        return {
            "code": result.returncode,
            "log": result.stderr,
            "output": files["GITHUB_OUTPUT"].read_text().splitlines(),
            "summary": files["GITHUB_STEP_SUMMARY"].read_text(),
            "pushed": NEW_BRANCH
            in _run(origin, GIT, "branch", "--format=%(refname:short)").stdout,
            **json.loads(files["FAKE_GH"].read_text()),
        }

    return run


@pytest.mark.parametrize(
    "others",
    [
        pytest.param([], id="alone"),
        pytest.param([_pr(20, NEW_BRANCH, fork=True)], id="fork-has-same-branch"),
        pytest.param([_pr(20, "patch-1")], id="title-on-other-branch"),
    ],
)
def test_release_pr_is_found_by_its_branch(run_calver, others):
    result = run_calver([*others, _pr(12, NEW_BRANCH)])

    assert result["code"] == 0, result["log"]
    assert (result["edited"], result["created"]) == ([12], [])
    assert result["output"][-1] == "pr-number=12"


@pytest.mark.parametrize(
    "others",
    [
        pytest.param([], id="no-pr"),
        pytest.param([_pr(20, NEW_BRANCH, fork=True)], id="fork-has-same-branch"),
        pytest.param([_pr(20, "patch-1")], id="title-on-other-branch"),
        pytest.param(
            [_pr(20, "patch-1", title="Update", body="See Release v2027.1.0")],
            id="text-on-other-branch",
        ),
    ],
)
def test_release_pr_is_created_when_its_branch_has_none(run_calver, others):
    result = run_calver(others)

    assert result["code"] == 0, result["log"]
    assert (result["edited"], result["created"]) == ([], [NEW_BRANCH])
    assert result["output"][-1] == "pr-number=99"
    assert result["summary"] == ""


def test_release_pr_of_an_earlier_month_is_named_and_not_edited(run_calver):
    result = run_calver(
        [_pr(20, OLD_BRANCH, fork=True), _pr(11, OLD_BRANCH), _pr(12, "patch-1")]
    )

    assert result["code"] == 0, result["log"]
    assert (result["edited"], result["created"]) == ([], [NEW_BRANCH])
    assert result["summary"].count("\n") == 1
    assert f"#11 ({OLD_BRANCH})" in result["summary"]
    assert not re.search("#(12|20|99)", result["summary"])
    assert result["summary"].split(" ", 1)[1].strip() in result["log"]


@pytest.mark.parametrize(
    ("branch", "fail"),
    [("main", "list"), ("main", "empty list"), (OLD_BRANCH, "list")],
)
def test_script_stops_when_the_pr_list_fails(run_calver, branch, fail):
    result = run_calver([_pr(12, NEW_BRANCH), _pr(11, OLD_BRANCH)], branch, fail)

    assert result["code"] != 0
    assert "Could not read the open pull requests" in result["log"]
    assert (result["edited"], result["created"]) == ([], [])
    assert (result["output"], result["pushed"]) == ([], False)


def test_script_stops_when_the_pr_is_not_created(run_calver):
    result = run_calver([], fail="create")

    assert result["code"] != 0
    assert result["output"] == []


def test_run_on_a_release_branch_edits_only_its_own_pr(run_calver):
    result = run_calver(
        [_pr(20, OLD_BRANCH, fork=True), _pr(12, NEW_BRANCH), _pr(11, OLD_BRANCH)],
        OLD_BRANCH,
    )

    assert result["code"] == 0, result["log"]
    assert (result["edited"], result["created"]) == ([11], [])
    assert result["output"][-2:] == ["tag-name=v2026.12.3", "pr-number=11"]


@pytest.mark.parametrize("branch", [OLD_BRANCH, "release/notes"])
def test_run_on_a_release_branch_without_release_pr_edits_nothing(run_calver, branch):
    # A person can open a PR from a branch such as "release/notes".
    result = run_calver(
        [_pr(20, "patch-1", title="Release v2026.12.3"), _pr(21, "release/notes")],
        branch,
    )

    assert result["code"] == 0, result["log"]
    assert (result["edited"], result["created"]) == ([], [])
    assert result["output"] == ["release-created=false"]

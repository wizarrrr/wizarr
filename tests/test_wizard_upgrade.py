"""The first starts of this version on a database of tag v2026.12.2.

tests/old_databases/v2026.12.2.sql says how the database was made. Each start
is a new process, as in production: `flask db upgrade`, then the app.
"""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import frontmatter
import pytest

ROOT = Path(__file__).resolve().parents[1]
OLD_DATABASE = ROOT / "tests" / "old_databases" / "v2026.12.2.sql"
START = """
import sys
from flask_migrate import upgrade
from app import create_app
from app.config import BaseConfig

class Config(BaseConfig):
    SQLALCHEMY_DATABASE_URI = "sqlite:///" + sys.argv[1]

with create_app(Config).app_context():
    upgrade()
create_app(Config)
"""


def _start(path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("TESTING", "FLASK_ENV")}
    env |= {"FLASK_SKIP_SCHEDULER": "true", "PYTHONPATH": str(ROOT)}
    result = subprocess.run(  # noqa: S603 - our own code
        [sys.executable, "-c", START, str(path)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-3000:]


def _steps(path: Path) -> dict[tuple[str, int], dict]:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT * FROM wizard_step"
        " WHERE server_type IN ('plex', 'jellyfin', 'emby') ORDER BY id"
    ).fetchall()
    connection.close()
    return {(row["server_type"], row["position"]): dict(row) for row in rows}


@pytest.fixture(scope="module")
def upgraded(tmp_path_factory):
    """The steps before the update, after the first and after the second start."""
    path = tmp_path_factory.mktemp("old") / "database.db"
    connection = sqlite3.connect(path)
    connection.executescript(OLD_DATABASE.read_text(encoding="utf-8"))
    connection.close()

    states = [_steps(path)]
    for _start_number in range(2):
        _start(path)
        states.append(_steps(path))
    return states


def test_the_old_database_opens_with_each_sqlite():
    # sqlite3 3.50 writes unistr(). An older SQLite does not have this function.
    assert "unistr(" not in OLD_DATABASE.read_text(encoding="utf-8")


@pytest.mark.parametrize("server_type", ["plex", "emby"])
def test_a_default_step_becomes_the_new_one(upgraded, server_type):
    before, after, _again = upgraded
    old, new = before[server_type, 1], after[server_type, 1]
    default = frontmatter.load(
        str(ROOT / "wizard_steps" / server_type / "02_download.md")
    )

    assert "Watch Anywhere" in old["markdown"]
    assert new["markdown"] == default.content
    assert new["title"] == default["title"]
    for column in set(old) - {"markdown", "updated_at"}:
        assert new[column] == old[column]


def test_an_edited_step_stays_exactly_as_it_is(upgraded):
    before, after, again = upgraded
    # The admin changed the text (the button is the old one), or the button.
    text, button = before["jellyfin", 1], before["jellyfin", 3]

    assert "Ask Sam if you need help." in text["markdown"]
    assert 'url="https://jellyfin.org/downloads"' in text["markdown"]
    assert 'url="https://example.com/my-apps"' in button["markdown"]
    for state in (after, again):
        assert state["jellyfin", 1] == text
        assert state["jellyfin", 3] == button


def test_all_other_steps_stay(upgraded):
    before, after, _again = upgraded
    changed = [key for key in before if before[key] != after[key]]

    assert list(after) == list(before)
    assert sorted(changed) == [("emby", 1), ("plex", 1)]


def test_the_second_start_changes_nothing(upgraded):
    _before, after, again = upgraded

    assert again == after

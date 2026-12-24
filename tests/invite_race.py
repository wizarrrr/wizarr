"""Many people join one invitation at the same time, in separate processes.

test_invite_people_race.py runs some rounds. For more rounds:

    uv run python -m tests.invite_race --rounds 300
"""

import argparse
import json
import multiprocessing
import os
import random
import signal
import sqlite3
import tempfile
import time
from collections import defaultdict
from pathlib import Path

SERVER_TYPES = ("jellyfin", "kavita")
# No person stops before the invitation is full, so each round fills it.
MAX_ATTEMPTS = 200


def _make_app(folder: Path, journal_mode: str):
    from app import create_app
    from app.config import BaseConfig
    from app.utils.session_cache import RobustFileSystemCache

    class RaceConfig(BaseConfig):
        # Wizarr uses the WAL journal, but not when TESTING is on.
        TESTING = journal_mode != "WAL"
        WTF_CSRF_ENABLED = False
        RATELIMIT_ENABLED = False
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{folder / 'race.db'}"
        SESSION_CACHELIB = RobustFileSystemCache(
            str(folder / "sessions"), threshold=0, mode=0o600
        )

    return create_app(RaceConfig)


def _set_up(folder: Path, journal_mode: str, rounds: int, max_people: int | None):
    """Make the database, and one invitation for each round."""
    from flask_migrate import upgrade

    from app.extensions import db
    from app.models import Invitation, MediaServer, Settings

    app = _make_app(folder, journal_mode)
    with app.app_context():
        upgrade()
        # Without an admin, each page leads to the setup.
        db.session.add(Settings(key="admin_username", value="admin"))
        servers = [
            MediaServer(name=kind, server_type=kind, url=f"http://{kind}.local")
            for kind in SERVER_TYPES
        ]
        for number in range(rounds):
            invitation = Invitation(
                code=f"RACE{number:04d}",
                used=False,
                unlimited=False,
                max_people=max_people,
            )
            invitation.servers.extend(servers)
            db.session.add(invitation)
        db.session.commit()


def _join(client, code: str, name: str) -> int:
    return client.post(
        "/invitation/process",
        data={
            "code": code,
            "username": name,
            "email": f"{name}@example.com",
            "password": "Invitee-Pass1",
            "confirm_password": "Invitee-Pass1",
        },
    ).status_code


def _person(folder, journal_mode, name, rounds, barrier, fail_rate, dies):
    """One process: this person joins the invitation of each round."""
    from app.services.media import client_base

    app = _make_app(folder, journal_mode)
    chance = random.Random(name)
    current = {"round": 0, "done": set()}
    log = (folder / f"accounts-{name}.jsonl").open("a", buffering=1)

    def create_user(self, username, *args, **kwargs):
        started = time.time()
        time.sleep(chance.uniform(0, 0.01))
        if dies:
            os.kill(os.getpid(), signal.SIGKILL)
        if chance.random() < fail_rate:
            raise RuntimeError("The media server is down")
        kind = self.server_row.server_type
        account = [current["round"], kind, username, started, time.time()]
        log.write(json.dumps(account) + "\n")
        current["done"].add(kind)
        return f"{current['round']}-{kind}-{username}"

    class Policy:
        def json(self):
            return {"Policy": {}}

    for kind in SERVER_TYPES:
        client_base.CLIENTS[kind].create_user = create_user
    jellyfin = client_base.CLIENTS["jellyfin"]
    jellyfin._set_specific_folders = jellyfin.set_policy = lambda *a, **k: None
    jellyfin.get = lambda *a, **k: Policy()
    client_base.notify = lambda *a, **k: None

    for number in range(rounds):
        current.update(round=number, done=set())
        browser = app.test_client()
        barrier.wait(timeout=120)
        for _attempt in range(MAX_ATTEMPTS):
            # Each round has other names: a server has each name one time.
            status = _join(browser, f"RACE{number:04d}", f"{name}{number}")
            if status == 404 or len(current["done"]) == len(SERVER_TYPES):
                break
            time.sleep(chance.uniform(0, 0.01))
        else:
            raise SystemExit(f"{name}: no end of round {number}")


def run(rounds, journal_mode, *, processes=8, max_people=5, fail_rate=0.3, dies=()):
    """Run the rounds. Return what the servers and the database count."""
    context = multiprocessing.get_context("spawn")
    with tempfile.TemporaryDirectory(prefix="wizarr-race-") as name:
        folder = Path(name)
        set_up = context.Process(
            target=_set_up, args=(folder, journal_mode, rounds, max_people)
        )
        set_up.start()
        set_up.join(timeout=120)
        assert set_up.exitcode == 0

        barrier = context.Barrier(processes)
        people = [
            context.Process(
                target=_person,
                args=(
                    folder,
                    journal_mode,
                    f"person{n}x",
                    rounds,
                    barrier,
                    fail_rate,
                    n in dies,
                ),
            )
            for n in range(processes)
        ]
        for person in people:
            person.start()
        for person in people:
            person.join(timeout=600)
        exit_codes = [person.exitcode for person in people]
        return _count(folder, exit_codes, rounds)


def _count(folder: Path, exit_codes: list, rounds: int) -> dict:
    accounts = defaultdict(set)
    spans = defaultdict(list)
    made = 0
    for path in folder.glob("accounts-*.jsonl"):
        for line in path.read_text().splitlines():
            number, _kind, username, started, ended = json.loads(line)
            made += 1
            accounts[number].add(username)
            spans[number].append((started, ended, username))
    together = sum(
        any(
            a[2] != b[2] and a[0] < b[1] and b[0] < a[1]
            for i, a in enumerate(rows)
            for b in rows[:i]
        )
        for rows in spans.values()
    )
    with sqlite3.connect(folder / "race.db") as conn:
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        used = dict(
            conn.execute(
                "SELECT substr(code, 5) + 0, count(p.used_at) FROM invitation i"
                " LEFT JOIN invitation_place p ON p.invite_id = i.id GROUP BY i.id"
            ).fetchall()
        )
        reserved = conn.execute(
            "SELECT count(*) FROM invitation_place"
            " WHERE used_at IS NULL OR claimed_at IS NOT NULL"
        ).fetchone()[0]
        full = conn.execute("SELECT count(*) FROM invitation WHERE used").fetchone()[0]
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    conn.close()
    return {
        "journal": journal,
        "exit_codes": exit_codes,
        "accounts": made,
        "people": [len(accounts[number]) for number in range(rounds)],
        "places": [used[number] for number in range(rounds)],
        "full": full,
        "reserved": reserved,
        "rounds_with_people_at_the_same_time": together,
        "integrity": integrity,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=300)
    parser.add_argument("--processes", type=int, default=8)
    parser.add_argument("--max-people", type=int, default=5)
    parser.add_argument("--fail-rate", type=float, default=0.3)
    parser.add_argument("--journal", choices=["WAL", "DELETE"], default="WAL")
    options = parser.parse_args()
    os.environ["FLASK_SKIP_SCHEDULER"] = "true"
    started = time.time()
    result = run(
        options.rounds,
        options.journal,
        processes=options.processes,
        max_people=options.max_people,
        fail_rate=options.fail_rate,
    )
    for name in ("people", "places"):
        counts = result.pop(name)
        result[name] = {n: counts.count(n) for n in sorted(set(counts))}
    print(options.journal, f"{time.time() - started:.0f} s", json.dumps(result))


if __name__ == "__main__":
    main()

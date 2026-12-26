"""RomM before 5.0 has no ``GET /api/activity`` and answers 404.

Wizarr reads the sessions every 30 seconds, and again for the dashboard. It
writes one line, and then does not ask that server again for one hour. A 404
of a proxy is a failed poll: RomM can be down for a moment.
"""

import logging
import threading
import time
from contextlib import ExitStack

import pytest
import requests

from app.models import MediaServer
from app.services.media import romm, service
from tests.fake_romm import TOKEN, FakeRomm
from tests.local_server import local_server

OLD, NEW = (4, 9, 2), (5, 5, 2)
GAME = {
    "user_id": 7,
    "username": "sam",
    "rom_id": 42,
    "rom_name": "Tetris",
    "device_id": "handheld",
    "device_type": "muOS",
}


@pytest.fixture
def start(session):
    """Start a server and connect Wizarr to it. Return the row."""
    with ExitStack() as servers:

        def _start(answer, name="Games"):
            server = MediaServer(
                name=name,
                server_type="romm",
                url=servers.enter_context(local_server(answer)),
                api_key=TOKEN,
            )
            session.add(server)
            session.commit()
            return server

        yield _start


def _games():
    sessions = service.get_now_playing_all_servers(use_cache=False)
    return [(s["server_name"], s["media_title"]) for s in sessions]


def _activity_requests(fake):
    return fake.requests.count(("GET", "/api/activity"))


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def _pass(seconds):
    """Forget what is older than *seconds*, as the cache does with the time."""
    romm._no_activity_api.expire(time.monotonic() + seconds)


def test_an_old_romm_gets_one_request_and_one_line(start, caplog):
    fake = FakeRomm(OLD)
    server = start(fake)

    for _ in range(3):
        assert _games() == []
        health = service.get_all_server_health(use_cache=False)[server.id]

    assert health["server_stats"]["version"] == "4.9.2"
    assert health["user_stats"]["active_sessions"] == 0
    assert _activity_requests(fake) == 1
    [line] = _warnings(caplog)
    assert server.url in line
    assert "RomM 5.0" in line


def test_two_polls_at_the_same_time_write_one_line(start, caplog):
    """The 30-second poll and the dashboard."""
    fake, both = FakeRomm(OLD), threading.Barrier(2, timeout=10)

    def answer(*request):
        both.wait()
        return fake(*request)

    server = start(answer)
    clients = [service.get_client_for_media_server(server) for _ in range(2)]

    results = service.run_parallel([c.now_playing for c in clients], deadline=10)

    assert results == [("ok", []), ("ok", [])]
    assert _activity_requests(fake) == 2
    assert len(_warnings(caplog)) == 1


def test_an_update_of_romm_is_seen_after_one_hour(start):
    fake = FakeRomm(OLD)
    start(fake)
    assert _games() == []
    fake.version, fake.activity = NEW, [GAME]

    _pass(55 * 60)
    assert _games() == []

    _pass(61 * 60)
    assert _games() == [("Games", "Tetris")]


def test_a_saved_server_is_asked_again_immediately(start):
    fake = FakeRomm(OLD)
    server = start(fake)
    assert _games() == []
    fake.version, fake.activity = NEW, [GAME]

    service.invalidate_server_caches(server.id)

    assert _games() == [("Games", "Tetris")]


def test_only_the_old_server_is_not_asked(start):
    old, new = FakeRomm(OLD), FakeRomm(NEW)
    new.activity = [GAME]
    start(old, "Old")
    start(new, "New")

    assert _games() == _games() == [("New", "Tetris")]

    assert _activity_requests(old) == 1
    assert _activity_requests(new) == 2


@pytest.mark.parametrize(
    "body", ["<h1>404 page not found</h1>", '{"message": "no Route matched"}', "[]"]
)
def test_a_404_of_a_proxy_is_a_failed_poll_each_time(start, caplog, body):
    fake = FakeRomm(NEW)
    fake.activity = [GAME]
    is_down = True

    def proxy(*request):
        return (404, {}, body) if is_down else fake(*request)

    client = service.get_client_for_media_server(start(proxy))

    for _ in range(2):
        caplog.clear()
        with pytest.raises(requests.HTTPError, match="404"):
            client.now_playing()
        assert any("Request failed: 404" in line for line in _warnings(caplog))

    is_down = False
    assert [s["media_title"] for s in client.now_playing()] == ["Tetris"]

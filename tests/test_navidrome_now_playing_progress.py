"""Navidrome now-playing sessions carry the real position and state.

Navidrome 0.65 (OpenSubsonic playbackReport) puts positionMs and state on each
getNowPlaying entry. Wizarr always showed 0 progress and "playing".
"""

from unittest.mock import patch

import pytest

from app.services.media.navidrome import NavidromeClient

# Fields as Navidrome 0.65.0 returned them for a live session.
ENTRY = {
    "username": "pat",
    "title": "Suite Sixties: A Waning Moment",
    "artist": "Mike Murley Quartet",
    "album": "Departure",
    "playerName": "Feishin",
    "duration": 364,
    "id": "5TiD7fFJFsSQ594bxKLNmt",
    "minutesAgo": 0,
    "positionMs": 20231,
    "state": "playing",
    "playbackRate": 1,
}


def _entry(**changes):
    client = NavidromeClient.__new__(NavidromeClient)
    client.url = "http://music.local"
    entry = {**ENTRY, **changes}
    for key, value in list(entry.items()):
        if value is None:
            del entry[key]
    return client._now_playing_entry(entry)


def test_position_and_progress_come_from_the_entry():
    session = _entry()
    assert session["position_ms"] == 20231
    assert session["duration_ms"] == 364_000
    assert session["progress"] == pytest.approx(20231 / 364_000)
    assert session["state"] == "playing"


@pytest.mark.parametrize(
    ("reported", "shown"),
    [
        ("paused", "paused"),
        ("PAUSED", "paused"),
        ("stopped", "stopped"),
        ("starting", "buffering"),
        ("something-new", "playing"),
    ],
)
def test_state_is_mapped(reported, shown):
    assert _entry(state=reported)["state"] == shown


def test_older_server_without_position_keeps_the_old_values():
    session = _entry(positionMs=None, state=None)
    assert session["position_ms"] == 0
    assert session["progress"] == 0.0
    assert session["state"] == "playing"


def test_progress_is_capped_and_bad_values_ignored():
    assert _entry(positionMs=999_999)["progress"] == 1.0
    assert _entry(positionMs=-5)["position_ms"] == 0
    assert _entry(positionMs="20231")["position_ms"] == 0
    assert _entry(duration=None)["progress"] == 0.0


def test_panel_shows_a_paused_navidrome_session(admin_client):
    session = _entry(state="paused")
    session.update(server_name="Tunes", server_type="navidrome", server_id=1)
    # Set here so this test does not depend on the key Navidrome uses for it.
    session["transcoding_info"] = {"is_transcoding": False, "direct_play": True}
    with patch(
        "app.blueprints.admin.routes.get_now_playing_all_servers",
        return_value=[session],
    ):
        body = admin_client.get("/now-playing-cards").get_data(as_text=True)
    assert "Unable to load now playing" not in body
    assert 'data-session-state="paused"' in body
    assert 'data-session-position="20231"' in body

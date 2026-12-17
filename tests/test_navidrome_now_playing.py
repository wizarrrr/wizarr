"""A Navidrome session does not break the now-playing panel.

The panel reads session.transcoding_info. Navidrome sessions had the key
"transcoding", so whenever someone listened on Navidrome the panel showed
"Unable to load now playing" for every server.
"""

from unittest.mock import patch

from app.services.media.navidrome import NavidromeClient

ROUTES = "app.blueprints.admin.routes"

ENTRY = {
    "username": "pat",
    "title": "So What",
    "artist": "Miles Davis",
    "album": "Kind of Blue",
    "playerName": "Feishin",
    "duration": 545,
    "id": "tr-1",
}


def _navidrome_session():
    client = NavidromeClient.__new__(NavidromeClient)
    client.url = "http://music.local"
    session = client._now_playing_entry(ENTRY)  # no coverArt, so no auth
    session.update(server_name="Tunes", server_type="navidrome", server_id=1)
    return session


def _panel(admin_client, sessions):
    with patch(f"{ROUTES}.get_now_playing_all_servers", return_value=sessions):
        return admin_client.get("/now-playing-cards").get_data(as_text=True)


def test_navidrome_session_has_transcoding_info():
    session = _navidrome_session()
    assert session["transcoding_info"] == {
        "is_transcoding": False,
        "direct_play": True,
    }


def test_panel_shows_a_navidrome_session(admin_client):
    body = _panel(admin_client, [_navidrome_session()])
    assert "Unable to load now playing" not in body
    assert "So What" in body


def test_panel_shows_a_session_without_transcoding_info(admin_client):
    # transcoding_info is not part of the documented now_playing() keys.
    session = _navidrome_session()
    del session["transcoding_info"]
    body = _panel(admin_client, [session])
    assert "Unable to load now playing" not in body
    assert "So What" in body

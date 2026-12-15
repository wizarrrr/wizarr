"""Music, audiobook and podcast sessions get a square art column.

The now-playing card's art column is shaped for 2:3 video posters, so square
album covers lost their sides.
"""

import re
from unittest.mock import patch


def _session(media_type, title):
    return {
        "user_name": "pat",
        "media_title": title,
        "media_type": media_type,
        "progress": 0.5,
        "state": "playing",
        "session_id": f"s-{title}",
        "client": "Player",
        "device_name": "Device",
        "position_ms": 1000,
        "duration_ms": 2000,
        "artwork_url": None,
        "thumbnail_url": None,
        "transcoding_info": {"is_transcoding": False, "direct_play": True},
        "server_name": "Server",
        "server_type": "jellyfin",
        "server_id": 1,
    }


def _art_columns(admin_client, sessions):
    with patch(
        "app.blueprints.admin.routes.get_now_playing_all_servers",
        return_value=sessions,
    ):
        body = admin_client.get("/now-playing-cards").get_data(as_text=True)
    assert "Unable to load now playing" not in body
    return re.findall(r'<div class="relative (w-\d+ md:w-\d+) flex-none">', body)


def test_audio_sessions_get_a_square_column(admin_client):
    sessions = [
        _session("track", "Song"),
        _session("Audio", "Jellyfin song"),
        _session("book", "Audiobook"),
        _session("podcast", "Show"),
    ]
    assert _art_columns(admin_client, sessions) == ["w-44 md:w-48"] * 4


def test_video_sessions_keep_the_poster_column(admin_client):
    sessions = [
        _session("movie", "Film"),
        _session("episode", "Ep"),
        _session(None, "?"),
    ]
    assert _art_columns(admin_client, sessions) == ["w-28 md:w-32"] * 3

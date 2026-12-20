"""The time text of a "Now Playing" card has no spaces in it.

The script in home.html updates the time only during playback. A paused
card kept the server text, and the Jinja whitespace showed as
"80: 18 / 110: 0 0".
"""

from flask import render_template

PAUSED = {
    "state": "paused",
    "progress": 0.73,
    "position_ms": (80 * 60 + 18) * 1000,
    "duration_ms": 110 * 60 * 1000,
    "transcoding_info": {"is_transcoding": False, "direct_play": True},
    "title": "Paused film",
    "user_name": "viewer",
    "server_type": "jellyfin",
    "server_name": "Home",
    "session_id": "s-1",
}


def test_paused_card_shows_the_time_without_spaces(app):
    with app.test_request_context("/"):
        html = render_template("admin/now_playing_cards.html", sessions=[PAUSED])

    assert '<span class="session-time-display">80:18 / 110:00</span>' in html
    assert ">80:18</span>" in html  # Position, in the details
    assert ">110:00</span>" in html  # Duration, in the details

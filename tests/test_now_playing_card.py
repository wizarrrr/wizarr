"""The card of a session on Home, and the count on the server card."""

import re
from unittest.mock import patch

import pytest


def _session(**overrides):
    return {
        "user_name": "pat",
        "media_title": "Tetris",
        "media_type": "game",
        "progress": 0.0,
        "state": "playing",
        "session_id": "7:handheld:42",
        "client": "muOS",
        "device_name": "",
        "transcoding_info": {"is_transcoding": False, "direct_play": True},
        "server_name": "Games",
        "server_type": "romm",
        "server_id": 1,
        **overrides,
    }


def _texts(admin_client, session):
    """The texts of the card, without the tags."""
    with patch(
        "app.blueprints.admin.routes.get_now_playing_all_servers",
        return_value=[session],
    ):
        body = admin_client.get("/now-playing-cards").get_data(as_text=True)
    return [text.strip() for text in re.findall(r">([^<]+)<", body) if text.strip()]


def test_the_device_is_on_the_card_when_it_has_its_own_name(admin_client):
    texts = _texts(admin_client, _session(client="Plex Web", device_name="Firefox"))

    assert "Plex Web · Firefox" in texts
    assert texts[texts.index("Device") + 1] == "Firefox"


@pytest.mark.parametrize("device_name", ["", None, "muOS"])
def test_no_device_without_a_name_of_its_own(admin_client, device_name):
    texts = _texts(admin_client, _session(device_name=device_name))

    assert "muOS" in texts
    assert not any("·" in text for text in texts)
    assert "Device" not in texts


@pytest.mark.parametrize(("server_type", "shown"), [("romm", True), ("komga", False)])
def test_the_server_card_counts_the_sessions_of_romm(admin_client, server_type, shown):
    health = {
        1: {
            "server_name": "Games",
            "server_type": server_type,
            "server_id": 1,
            "user_stats": {"total_users": 5, "active_sessions": 2},
            "server_stats": {"version": "5.5.2", "transcoding_sessions": 0},
        }
    }
    with patch("app.services.media.service.get_all_server_health", return_value=health):
        body = admin_client.get("/server-health-card").get_data(as_text=True)

    assert "v5.5.2" in body
    assert (">Active<" in re.sub(r"\s+", "", body)) is shown

"""The table with the official apps of the media servers (app/services/app_links.py)."""

import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.models import Invitation, MediaServer
from app.services.app_links import APP_LINKS, all_apps_url, device_groups

APP_DIR = Path(__file__).resolve().parents[1] / "app"
STORES = {
    "apps.apple.com",
    "play.google.com",
    "www.amazon.com",
    "channelstore.roku.com",
    "apps.microsoft.com",
}
# The sites of each project, and the store pages that its download page links to.
OWN_SITES = {
    "plex": {"www.plex.tv", "support.plex.tv"},
    "jellyfin": {
        "jellyfin.org",
        "github.com",
        "www.samsung.com",
        "us.lgappstv.com",
    },
    "emby": {"emby.media"},
    "audiobookshelf": {"www.audiobookshelf.org"},
}


@pytest.mark.parametrize("server_type", sorted(OWN_SITES))
def test_each_link_goes_to_the_project_or_to_a_store(server_type):
    for url in APP_LINKS[server_type].values():
        parts = urlsplit(url)
        assert parts.scheme == "https"
        assert parts.hostname in STORES | OWN_SITES[server_type], url


@pytest.mark.parametrize("server_type", ["plex", "jellyfin", "emby"])
def test_phones_tvs_and_computers_have_an_app(server_type):
    groups = device_groups(server_type)

    assert [group.key for group in groups] == ["phone", "tv", "computer"]
    devices = {device.key: device for group in groups for device in group.devices}
    assert {"iphone", "ipad", "android", "windows", "mac", "linux"} <= set(devices)
    assert {"apple_tv", "android_tv", "fire_tv", "roku", "samsung", "lg"} <= set(
        devices
    )
    for device in devices.values():
        assert device.url == APP_LINKS[server_type][device.key]
        assert str(device.label)
    # Each address of the table is on the page: no key with a typing error.
    assert set(APP_LINKS[server_type]) == {"all", *devices}


def test_a_device_without_an_official_app_is_not_there():
    assert "playstation" in APP_LINKS["plex"]
    assert "playstation" not in APP_LINKS["jellyfin"]
    assert "playstation" not in APP_LINKS["emby"]


def test_a_server_type_without_apps():
    assert device_groups("komga") == []
    assert all_apps_url("komga") is None
    # Only a general page.
    assert device_groups("audiobookshelf") == []
    assert all_apps_url("audiobookshelf")


def test_the_addresses_are_only_in_the_table():
    addresses = {url for links in APP_LINKS.values() for url in links.values()}
    for path in (APP_DIR / "templates").rglob("*"):
        if path.suffix in {".html", ".txt"}:
            text = path.read_text(encoding="utf-8")
            assert not [url for url in addresses if url in text], path


@pytest.mark.parametrize("server_type", ["plex", "jellyfin", "emby", "audiobookshelf"])
def test_the_done_page_uses_the_table(client, session, server_type):
    server = MediaServer(name="Family", server_type=server_type, url="http://lan")
    invitation = Invitation(code="DONE0001", unlimited=True)
    invitation.servers.append(server)
    session.add_all([server, invitation])
    session.commit()
    with client.session_transaction() as guest:
        guest["wizard_access"] = "DONE0001"

    html = client.get("/wizard/complete").get_data(as_text=True)

    link = re.search(r'<a href="([^"]+)"[^>]*>(?:(?!</a>).)*Get the app', html, re.S)
    assert link
    assert link[1] == APP_LINKS[server_type]["all"]

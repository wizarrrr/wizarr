"""Wizard poster URLs do not give an invitee the media server credential.

The recently-added widget shows posters as /image-proxy?token=... URLs. Each
invitee sees these URLs. The token must not let the invitee recover the admin
token or API key, the internal host, or the upstream path, for any server type.
"""

import base64
from urllib.parse import unquote_plus

import pytest

from app.models import MediaServer
from app.services.image_proxy import ImageProxyService
from app.services.media.jellyfin import JellyfinClient
from app.services.media.service import get_client_for_media_server

ADMIN_SECRET = "AdminSecret8d2f6b"
HOST = "media-host.lan"

# One poster URL per server type, in the form that the client builds it.
POSTERS = [
    pytest.param(
        "plex",
        f"http://{HOST}:32400",
        # PlexServer.transcodeImage (plex.py _recent_item / _small_image_url)
        f"http://{HOST}:32400/photo/:/transcode?url=%2Flibrary%2Fmetadata%2F42"
        f"%2Fthumb%2F1700000000&width=300&height=450&X-Plex-Token={ADMIN_SECRET}",
        id="plex",
    ),
    pytest.param(
        "jellyfin",
        f"http://{HOST}:8096",
        # jellyfin.py _recent_items_in
        f"http://{HOST}:8096/Items/abc123/Images/Primary?maxHeight=400&quality=90"
        f"&api_key={ADMIN_SECRET}",
        id="jellyfin",
    ),
    pytest.param(
        "emby",
        f"http://{HOST}:8096",
        # EmbyClient uses the Jellyfin builder
        f"http://{HOST}:8096/Items/abc123/Images/Primary?maxHeight=400&quality=90"
        f"&api_key={ADMIN_SECRET}",
        id="emby",
    ),
    pytest.param(
        "audiobookshelf",
        f"http://{HOST}:13378",
        # audiobookshelf.py _recent_item (the token goes in a header)
        f"http://{HOST}:13378/api/items/li_42/cover",
        id="audiobookshelf",
    ),
    pytest.param(
        "komga",
        f"http://{HOST}:25600",
        # komga.py get_recent_items (the key goes in a header)
        f"http://{HOST}:25600/api/v1/books/0B12/thumbnail",
        id="komga",
    ),
]


def _token(proxy_url: str) -> str:
    assert proxy_url.startswith("/image-proxy?token=")
    return unquote_plus(proxy_url.split("token=", 1)[1])


def _decoded(token: str) -> bytes:
    return base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))


def _assert_nothing_recoverable(proxy_url: str, upstream_url: str) -> None:
    token = _token(proxy_url)
    raw = _decoded(token)
    for visible in (proxy_url, token, raw.decode("latin-1")):
        assert ADMIN_SECRET not in visible
        assert HOST not in visible
        assert "X-Plex-Token" not in visible
        assert "api_key" not in visible
    # Not even a fragment of the upstream path is in the decoded bytes.
    path = upstream_url.split(HOST, 1)[1].split("?", 1)[0]
    assert path.encode() not in raw
    assert b'"url"' not in raw


@pytest.mark.parametrize(("server_type", "server_url", "poster"), POSTERS)
def test_poster_proxy_url_discloses_nothing(
    app, session, server_type, server_url, poster
):
    server = MediaServer(name=server_type, server_type=server_type, url=server_url)
    server.api_key = ADMIN_SECRET
    session.add(server)
    session.commit()
    # The server routes do this on create, edit and delete. Server ids are
    # used again between tests, so the cached origin can be from another row.
    ImageProxyService.forget_server(server.id)

    client = get_client_for_media_server(server)
    proxy_url = client.generate_image_proxy_url(poster)

    _assert_nothing_recoverable(proxy_url, poster)

    # The server can still resolve the token, and the token does not even
    # carry the credential: the proxy adds it again as a header.
    mapping = ImageProxyService.validate_token(_token(proxy_url))
    assert mapping is not None
    assert mapping["server_id"] == server.id
    assert ADMIN_SECRET not in mapping["url"]


def test_jellyfin_recent_items_builder_output_discloses_nothing(app, session):
    """Run the real Jellyfin builder, which adds &api_key= to the upstream URL."""
    server = MediaServer(name="jf", server_type="jellyfin", url=f"http://{HOST}:8096")
    server.api_key = ADMIN_SECRET
    session.add(server)
    session.commit()
    ImageProxyService.forget_server(server.id)

    class _Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "Items": [{"Id": "abc123", "Name": "M", "ImageTags": {"Primary": "t"}}]
            }

    client = get_client_for_media_server(server)
    assert isinstance(client, JellyfinClient)
    client.get = lambda *args, **kwargs: _Reply()

    items = client._recent_items_in(None, 5)

    assert items, "the builder returned no items"
    for item in items:
        _assert_nothing_recoverable(
            item["thumb"], f"http://{HOST}:8096/Items/abc123/Images/Primary"
        )

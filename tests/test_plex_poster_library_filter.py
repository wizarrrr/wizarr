"""The join page background only shows posters from enabled libraries.

/cinema-posters is public, so a disabled library (home video, say) must not
show up there. A server that has never been scanned has no library rows and
keeps using every section.
"""

from itertools import chain
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from app.models import Library, MediaServer
from app.services.media.emby import EmbyClient
from app.services.media.jellyfin import JellyfinClient
from app.services.media.plex import PlexClient
from app.services.media.utils import enabled_library_names
from app.services.wizard_widgets import widget_library_names


def _server(session, libraries=()):
    server = MediaServer(
        name="Plex", server_type="plex", url="http://plex.local", api_key="token"
    )
    session.add(server)
    session.commit()
    for i, (name, enabled) in enumerate(libraries):
        session.add(
            Library(external_id=str(i), name=name, enabled=enabled, server_id=server.id)
        )
    session.commit()
    return server


def _item(title):
    item = Mock(spec=["title", "thumb"])
    item.title = title
    item.thumb = f"/library/metadata/{title}/thumb"
    return item


def _section(title):
    section = Mock(spec=["title", "type", "recentlyAdded"])
    section.title = title
    section.type = "movie"
    section.recentlyAdded.return_value = [_item(f"{title}-item")]
    return section


def _client(server, sections):
    client = PlexClient.__new__(PlexClient)
    client.server_id = server.id
    client.url = server.url
    client._server = Mock()
    client._server.transcoderPhoto = False
    client._server.url = lambda key, includeToken=True: f"{server.url}{key}"
    client._server.library.sections.return_value = sections
    client.generate_image_proxy_url = lambda url: url
    return client


def test_movie_posters_skip_disabled_libraries(session):
    server = _server(session, [("Movies", True), ("Home Videos", False)])
    movies, home = _section("Movies"), _section("Home Videos")

    posters = _client(server, [movies, home]).get_movie_posters(limit=10)

    assert posters == ["http://plex.local/library/metadata/Movies-item/thumb"]
    home.recentlyAdded.assert_not_called()


def test_library_names_match_case_insensitively(session):
    server = _server(session, [("movies", True)])

    posters = _client(server, [_section("Movies")]).get_movie_posters(limit=10)

    assert len(posters) == 1


def test_never_scanned_server_uses_every_section(session):
    server = _server(session)

    posters = _client(
        server, [_section("Movies"), _section("Home Videos")]
    ).get_movie_posters(limit=10)

    assert len(posters) == 2


# ─── Jellyfin and Emby ──────────────────────────────────────────────────────

FOLDERS = {"films": "Films", "home": "Home Videos", "kids": "Kids"}
FILMS = {
    "films": [("film-new", "2026-03-01"), ("film-old", "2026-01-01")],
    "home": [("holiday", "2026-04-01")],
    "kids": [("cartoon", "2026-02-01")],
}


def _jellyfin(cls, server):
    """A client that answers as Jellyfin: without ParentId, all libraries."""
    client = cls(media_server=server)
    client.generate_image_proxy_url = lambda url: url

    def get(path, params=None):
        if path == "/Library/MediaFolders":
            items = [{"Id": key, "Name": name} for key, name in FOLDERS.items()]
        else:
            parent = (params or {}).get("ParentId")
            films = FILMS[parent] if parent else chain(*FILMS.values())
            films = sorted(films, key=lambda film: film[1], reverse=True)
            items = [{"Id": name, "DateCreated": date} for name, date in films]
        return Mock(json=lambda: {"Items": items})

    client.get = get
    return client


def _film_ids(posters):
    return [url.split("/Items/")[1].split("/")[0] for url in posters]


@pytest.mark.parametrize("cls", [JellyfinClient, EmbyClient])
@pytest.mark.parametrize(
    ("libraries", "expected"),
    [
        ([], ["holiday", "film-new", "cartoon", "film-old"]),
        (
            [("films", True), ("Home Videos", False), ("Kids", True)],
            ["film-new", "cartoon", "film-old"],
        ),
        ([("Films", False), ("Home Videos", False), ("Kids", False)], []),
    ],
    ids=["never-scanned", "one-disabled", "all-disabled"],
)
def test_jellyfin_and_emby_posters(session, cls, libraries, expected):
    client = _jellyfin(cls, _server(session, libraries))

    assert _film_ids(client.get_movie_posters(limit=10)) == expected


@pytest.mark.parametrize("cls", [JellyfinClient, EmbyClient])
def test_the_limit_is_for_all_libraries_together(session, cls):
    client = _jellyfin(cls, _server(session, [("Films", True), ("Kids", True)]))

    assert _film_ids(client.get_movie_posters(limit=2)) == ["film-new", "cartoon"]


def test_a_database_error_does_not_mean_every_library(monkeypatch):
    library = Mock()
    library.query.filter_by.side_effect = OperationalError("", {}, Exception("locked"))
    monkeypatch.setattr("app.services.media.utils.Library", library)

    with pytest.raises(OperationalError):
        enabled_library_names(1)


def test_the_strip_and_the_background_use_the_same_rule(session):
    server = _server(session, [("Movies", True), ("Home Videos", False)])

    assert enabled_library_names(server.id) == {"Movies"}
    assert widget_library_names(server) == {"Movies"}

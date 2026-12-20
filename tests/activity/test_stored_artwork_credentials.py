"""Stored artwork URLs carry no media server credentials.

The activity monitor stores the artwork URL of each session. The media clients
build these URLs with the admin credential in the query (Plex X-Plex-Token,
Jellyfin/Emby api_key, Navidrome Subsonic u/t/s) or in the userinfo. Wizarr
stores and shows the URL without the credential: in the session API, the JSON
and CSV exports and the database. The image proxy adds the credential again
on the server side when it gets the image.
"""

import csv
import hashlib
import importlib.util
import inspect
import io
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import create_engine, text

import app.services.image_proxy as image_proxy
from app import create_app
from app.config import BaseConfig
from app.extensions import db
from app.models import MediaServer
from app.services.activity.ingestion import ActivityIngestionService
from app.services.image_proxy import ImageProxyService
from app.services.media.emby import EmbyClient
from app.services.media.jellyfin import JellyfinClient
from app.services.media.navidrome import NavidromeClient
from tests.activity.conftest import make_event
from tests.test_image_proxy_token import _FakeUpstream

pytestmark = pytest.mark.usefixtures("clear_media_caches")

SECRET = "AdminSecret8d2f6b"  # test fixture, not a real credential
PREVIOUS_HEAD = "20261201_admin_session_token"
REVISION = "20261220_scrub_artwork_creds"


def _server(session, server_type, url, api_key=SECRET):
    server = MediaServer(
        name=server_type, server_type=server_type, url=url, api_key=api_key
    )
    session.add(server)
    session.commit()
    # Server ids are used again between tests, so a cached origin can be
    # from another row.
    ImageProxyService.forget_server(server.id)
    return server


def _query(url):
    return parse_qs(urlsplit(url).query, keep_blank_values=True)


def _stored_urls(session_row_id):
    row = db.session.execute(
        text("SELECT artwork_url, thumbnail_url FROM activity_session WHERE id = :id"),
        {"id": session_row_id},
    ).one()
    return row.artwork_url, row.thumbnail_url


def _navidrome_urls(server):
    client = NavidromeClient(media_server=server)
    entry = client._now_playing_entry(
        {"id": "np-1", "username": "alice", "title": "Song", "coverArt": "al-42"}
    )
    return entry["artwork_url"], entry["thumbnail_url"]


def _jellyfin_urls(server, client_class):
    client = client_class(media_server=server)
    urls = client._get_artwork_urls("item-1", "movie")
    return urls["artwork_url"], urls["thumbnail_url"]


# ─── Each client: the stored session row has no credential ──────────────────


def test_navidrome_session_is_stored_without_subsonic_auth(app, session):
    server = _server(session, "navidrome", "http://navidrome.lan:4533")
    artwork_url, _ = _navidrome_urls(server)
    # The client still builds the URL with the auth for the live card.
    assert _query(artwork_url)["t"]

    row = ActivityIngestionService().record_activity_event(
        make_event("session_start", server.id, artwork_url=artwork_url)
    )

    stored, _ = _stored_urls(row.id)
    query = _query(stored)
    for name in ("u", "t", "s", "p"):
        assert name not in query
    # The non-credential parameters stay, so the URL still points at the cover.
    assert query["id"] == ["al-42"]
    assert stored.startswith("http://navidrome.lan:4533/rest/getCoverArt?")


@pytest.mark.parametrize("client_class", [JellyfinClient, EmbyClient])
def test_jellyfin_and_emby_sessions_are_stored_without_api_key(
    app, session, client_class
):
    server_type = "jellyfin" if client_class is JellyfinClient else "emby"
    server = _server(session, server_type, "http://media.lan:8096")
    artwork_url, thumbnail_url = _jellyfin_urls(server, client_class)
    assert SECRET in artwork_url

    row = ActivityIngestionService().record_activity_event(
        make_event(
            "session_start",
            server.id,
            artwork_url=artwork_url,
            thumbnail_url=thumbnail_url,
        )
    )

    stored_artwork, stored_thumbnail = _stored_urls(row.id)
    for stored in (stored_artwork, stored_thumbnail):
        assert SECRET not in stored
        assert "api_key" not in stored
    assert stored_artwork == (
        "http://media.lan:8096/Items/item-1/Images/Primary?maxHeight=400&quality=85"
    )


@pytest.mark.parametrize(
    ("server_type", "server_url", "artwork_url", "expected"),
    [
        pytest.param(
            "plex",
            "http://plex.lan:32400",
            # PlexServer.transcodeImage, as plex.py _small_image_url gives it
            "http://plex.lan:32400/photo/:/transcode?url=%2Flibrary%2Fmetadata"
            f"%2F42%2Fthumb%2F1700000000&width=300&height=450&X-Plex-Token={SECRET}",
            "http://plex.lan:32400/photo/:/transcode?url=%2Flibrary%2Fmetadata"
            "%2F42%2Fthumb%2F1700000000&width=300&height=450",
            id="plex",
        ),
        pytest.param(
            "audiobookshelf",
            f"http://wizarr:{SECRET}@abs.lan:13378",
            # audiobookshelf.py now_playing with a server URL that has userinfo
            f"http://wizarr:{SECRET}@abs.lan:13378/api/items/li_1/cover",
            "http://abs.lan:13378/api/items/li_1/cover",
            id="userinfo",
        ),
    ],
)
def test_other_sessions_are_stored_without_credentials(
    app, session, server_type, server_url, artwork_url, expected
):
    server = _server(session, server_type, server_url)

    row = ActivityIngestionService().record_activity_event(
        make_event(
            "session_start",
            server.id,
            artwork_url=artwork_url,
            thumbnail_url=artwork_url,
        )
    )

    assert _stored_urls(row.id) == (expected, expected)


# ─── A stored row with a credential is shown without it ─────────────────────


@pytest.fixture
def legacy_row(app, session):
    """A session row that has the credential in its stored URLs."""
    server = _server(session, "navidrome", "http://navidrome.lan:4533")
    artwork_url, _ = _navidrome_urls(server)
    row = ActivityIngestionService().record_activity_event(
        make_event("session_start", server.id)
    )
    db.session.execute(
        text(
            "UPDATE activity_session SET artwork_url = :artwork,"
            " thumbnail_url = :thumbnail WHERE id = :id"
        ),
        {
            "artwork": artwork_url,
            "thumbnail": f"http://jf.lan:8096/Items/1/Images/Backdrop?api_key={SECRET}",
            "id": row.id,
        },
    )
    db.session.commit()
    db.session.expire_all()
    return row.id


def _assert_no_credential(value):
    text_value = value if isinstance(value, str) else json.dumps(value)
    assert SECRET not in text_value
    assert "api_key" not in text_value
    for url in (value["artwork_url"], value["thumbnail_url"]):
        assert not {"u", "t", "s", "p"} & set(_query(url))


def test_session_detail_does_not_show_credentials(admin_client, legacy_row):
    response = admin_client.get(f"/activity/session/{legacy_row}")

    assert response.status_code == 200
    body = response.get_json()
    _assert_no_credential(body)
    assert _query(body["artwork_url"])["id"] == ["al-42"]


def test_json_export_does_not_show_credentials(admin_client, legacy_row):
    response = admin_client.get("/activity/export?format=json")

    assert response.status_code == 200
    rows = json.loads(response.get_data(as_text=True))
    assert [row["id"] for row in rows] == [legacy_row]
    _assert_no_credential(rows[0])


def test_csv_export_does_not_show_credentials(admin_client, legacy_row):
    response = admin_client.get("/activity/export?format=csv")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert len(list(csv.reader(io.StringIO(body)))) == 2
    assert "getCoverArt" not in body
    assert SECRET not in body


# ─── The image proxy adds fresh Subsonic auth for Navidrome ─────────────────


@pytest.fixture
def upstream(monkeypatch):
    """Send each upstream fetch of the proxy to one _FakeUpstream."""
    fake = _FakeUpstream()
    monkeypatch.setattr(
        ImageProxyService,
        "get_session",
        classmethod(lambda cls, url, server_id: fake),
    )
    return fake


def _proxy(app, client, url, server_id):
    with app.app_context():
        token = ImageProxyService.generate_token(url, server_id=server_id)
    return client.get(f"/image-proxy?token={token}")


def _assert_fresh_subsonic_auth(params, password=SECRET):
    assert params["u"] == "admin"
    assert (
        params["t"]
        == hashlib.md5(  # noqa: S324  # Subsonic token format
            (password + params["s"]).encode()
        ).hexdigest()
    )


def test_proxy_adds_fresh_subsonic_auth_to_a_stored_navidrome_url(
    app, client, session, upstream
):
    server = _server(session, "navidrome", "http://navidrome.lan:4533")
    artwork_url, _ = _navidrome_urls(server)
    stored = image_proxy.strip_url_credentials(artwork_url)

    response = _proxy(app, client, stored, server.id)

    assert response.status_code == 200
    assert upstream.url == stored
    first = upstream.kwargs["params"]
    _assert_fresh_subsonic_auth(first)

    # The next fetch (after the image cache expires) uses a new salt.
    ImageProxyService._image_cache.clear()
    assert _proxy(app, client, stored, server.id).status_code == 200
    second = upstream.kwargs["params"]
    _assert_fresh_subsonic_auth(second)
    assert second["s"] != first["s"]


def test_now_playing_navidrome_token_has_no_subsonic_auth(
    app, client, session, upstream
):
    server = _server(session, "navidrome", "http://navidrome.lan:4533")
    artwork_url, _ = _navidrome_urls(server)
    old_salt = _query(artwork_url)["s"][0]

    with app.app_context():
        token = ImageProxyService.generate_token(artwork_url, server_id=server.id)
        ImageProxyService._token_cache.clear()
        mapping = ImageProxyService.validate_token(token)

    assert mapping is not None
    assert not {"u", "t", "s", "p"} & set(_query(mapping["url"]))
    assert _query(mapping["url"])["id"] == ["al-42"]

    # The now-playing card still loads: the proxy signs the request itself.
    assert client.get(f"/image-proxy?token={token}").status_code == 200
    _assert_fresh_subsonic_auth(upstream.kwargs["params"])
    assert upstream.kwargs["params"]["s"] != old_salt


def test_proxy_sends_no_subsonic_auth_to_a_foreign_origin(
    app, client, session, upstream
):
    server = _server(session, "navidrome", "http://navidrome.lan:4533")
    external_url = "https://cdn.example.com/cover.jpg?size=300"

    response = _proxy(app, client, external_url, server.id)

    assert response.status_code == 200
    assert upstream.url == external_url
    assert not upstream.kwargs.get("params")
    assert upstream.request_headers == {}


# ─── strip_url_credentials and the migration: the same cases ─────────────────

ND_URL = "http://navidrome.lan:4533"
ABS_URL = "http://abs.lan:13378"
STRIP_CASES = [
    # (url, URL of the media server or None, expected)
    (None, None, None),
    ("", None, ""),
    (12, None, 12),
    (b"http://h/a?api_key=k", None, b"http://h/a?api_key=k"),
    ("http://h/a.jpg", None, "http://h/a.jpg"),
    ("http://h/a.jpg?width=400", None, "http://h/a.jpg?width=400"),
    ("HTTP://H/a?", None, "HTTP://H/a?"),
    (f"http://h/a?api_key={SECRET}", None, "http://h/a"),
    (f"http://h/a?ApiKey={SECRET}&x=1", None, "http://h/a?x=1"),
    (f"http://h/a?x=1&X-Plex-Token={SECRET}#f", None, "http://h/a?x=1#f"),
    (f"http://h/a?X-Emby-Token={SECRET}", None, "http://h/a"),
    (f"http://h/a?x-mediabrowser-token={SECRET}", None, "http://h/a"),
    (
        f"http://h/a?access_token={SECRET}&auth={SECRET}&password={SECRET}",
        None,
        "http://h/a",
    ),
    (f"http://admin:{SECRET}@h:80/a?x=1", None, "http://h:80/a?x=1"),
    # Other parameters keep their original encoding.
    ("http://h/a?url=%2Fx%2Fy&q=a+b&api_key=k", None, "http://h/a?url=%2Fx%2Fy&q=a+b"),
    ("not a url", None, "not a url"),
    # ";" parameters, a URL in a value, a fragment, a name in another form.
    (f"http://h/a?x=1;X-Plex-Token={SECRET}", None, "http://h/a?x=1"),
    (f"{ND_URL}/rest/ping;t={SECRET};x=1", None, f"{ND_URL}/rest/ping;x=1"),
    (
        f"http://h/photo/:/transcode?url=%2Fthumb%3FX-Plex-Token%3D{SECRET}&width=1",
        None,
        "http://h/photo/:/transcode?url=%2Fthumb&width=1",
    ),
    (
        "http://h/t?url=http%3A%2F%2F127.0.0.1%3A32400%2Fthumb%3FX-Plex-Token%3D"
        f"{SECRET}",
        None,
        "http://h/t?url=http%3A%2F%2F127.0.0.1%3A32400%2Fthumb",
    ),
    (f"http://h/a?x=1#X-Plex-Token={SECRET}", None, "http://h/a?x=1"),
    (f"http://h/a#?api_key={SECRET}", None, "http://h/a"),
    (f"http://h/a?X-Plex-Token%3D{SECRET}", None, "http://h/a"),
    (f"http://h/a?%58-Plex-Token={SECRET}", None, "http://h/a"),
    (f"http://h/a? X-Plex-Token ={SECRET}", None, "http://h/a"),
    (f"http://[::1/a?X-Plex-Token={SECRET}", None, "http://[::1/a"),
    # The Subsonic names go from a Subsonic endpoint and from the server URLs.
    (
        f"{ND_URL}/rest/getCoverArt?id=al-1&u=admin&t={SECRET}&s=abc&p=enc:00&v=1",
        None,
        f"{ND_URL}/rest/getCoverArt?id=al-1&v=1",
    ),
    (
        f"{ND_URL}/rest/getCoverArt.view?id=1&t={SECRET}",
        None,
        f"{ND_URL}/rest/getCoverArt.view?id=1",
    ),
    (
        f"{ABS_URL}/api/items/1/cover?token={SECRET}",
        ABS_URL,
        f"{ABS_URL}/api/items/1/cover",
    ),
    (f"http://h/a?id=1&u=admin&t={SECRET}&s=abc", "http://h", "http://h/a?id=1"),
    # ...and stay in the URLs of other sites.
    (
        "https://www.gravatar.com/avatar/abc?s=200&d=mm",
        None,
        "https://www.gravatar.com/avatar/abc?s=200&d=mm",
    ),
    (
        "https://cdn.example.com/cover.jpg?t=1699999999&s=600",
        ABS_URL,
        "https://cdn.example.com/cover.jpg?t=1699999999&s=600",
    ),
    (
        "https://images.example.com/i.jpg?token=signed&expires=1",
        ABS_URL,
        "https://images.example.com/i.jpg?token=signed&expires=1",
    ),
    (
        "https://image.tmdb.org/t/p/w500/x.jpg?p=1",
        None,
        "https://image.tmdb.org/t/p/w500/x.jpg?p=1",
    ),
]


def _migration_module():
    path = (
        Path(__file__).parents[2]
        / "migrations/versions/20261220_scrub_artwork_url_credentials.py"
    )
    spec = importlib.util.spec_from_file_location("scrub_artwork_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("url", "server_url", "expected"), STRIP_CASES)
def test_strip_url_credentials(url, server_url, expected):
    origin = image_proxy.url_origin(server_url) if server_url else None

    assert image_proxy.strip_url_credentials(url, origin) == expected


@pytest.mark.parametrize(("url", "server_url", "expected"), STRIP_CASES)
def test_migration_uses_the_same_rules(url, server_url, expected):
    migration = _migration_module()
    origin = migration.url_origin(server_url) if server_url else None

    assert migration.strip_url_credentials(url, origin) == expected


def test_migration_has_a_copy_of_the_rules():
    """The code of the rules is the same text in both files."""
    migration = _migration_module()
    for name in (
        "url_origin",
        "_param_name",
        "_strip_params",
        "_strip",
        "strip_url_credentials",
    ):
        assert inspect.getsource(getattr(migration, name)) == inspect.getsource(
            getattr(image_proxy, name)
        )
    assert migration.CREDENTIAL_QUERY_PARAMS == image_proxy.CREDENTIAL_QUERY_PARAMS


@pytest.mark.parametrize(
    "url",
    [
        "https://www.gravatar.com/avatar/abc?s=200&d=mm",
        "https://cdn.example.com/c.jpg?t=1&token=x",
    ],
)
def test_session_keeps_the_parameters_of_another_site(app, session, url):
    server = _server(session, "audiobookshelf", ABS_URL)

    row = ActivityIngestionService().record_activity_event(
        make_event("session_start", server.id, artwork_url=url, thumbnail_url=url)
    )

    assert _stored_urls(row.id) == (url, url)


def test_session_of_a_server_is_stored_without_its_token(app, session):
    server = _server(session, "audiobookshelf", ABS_URL)
    url = f"{ABS_URL}/api/items/1/cover?token={SECRET}&width=400"

    row = ActivityIngestionService().record_activity_event(
        make_event("session_start", server.id, artwork_url=url)
    )

    assert _stored_urls(row.id)[0] == f"{ABS_URL}/api/items/1/cover?width=400"


# ─── Migration: the stored rows lose their credentials ──────────────────────


@pytest.fixture
def engine(tmp_path):
    """Give a new database at the revision before the migration."""
    db_url = f"sqlite:///{tmp_path / 'migration.db'}"

    class Config(BaseConfig):
        TESTING = True
        SQLALCHEMY_DATABASE_URI = db_url

    app = create_app(Config)  # type: ignore[arg-type]
    engine = create_engine(db_url)
    with app.app_context():
        upgrade(revision=PREVIOUS_HEAD)
        yield engine
    engine.dispose()


SEEDED_ROWS = [
    # (artwork_url, thumbnail_url, expected artwork_url, expected thumbnail_url)
    (
        "http://navidrome.lan:4533/rest/getCoverArt?id=al-1&u=admin"
        f"&t={hashlib.md5(b'x').hexdigest()}&s=Ab12Cd&v=1.16.1&c=wizarr&f=json",  # noqa: S324
        None,
        "http://navidrome.lan:4533/rest/getCoverArt?id=al-1&v=1.16.1&c=wizarr&f=json",
        None,
    ),
    (
        f"http://jf.lan:8096/Items/1/Images/Primary?maxHeight=400&quality=85&api_key={SECRET}",
        f"http://jf.lan:8096/Items/1/Images/Backdrop?maxWidth=480&quality=60&api_key={SECRET}",
        "http://jf.lan:8096/Items/1/Images/Primary?maxHeight=400&quality=85",
        "http://jf.lan:8096/Items/1/Images/Backdrop?maxWidth=480&quality=60",
    ),
    (
        "http://plex.lan:32400/photo/:/transcode?url=%2Flibrary%2Fmetadata%2F42"
        f"&width=300&X-Plex-Token={SECRET}",
        f"http://plex.lan:32400/library/metadata/42/art?X-Plex-Token={SECRET}",
        "http://plex.lan:32400/photo/:/transcode?url=%2Flibrary%2Fmetadata%2F42"
        "&width=300",
        "http://plex.lan:32400/library/metadata/42/art",
    ),
    (
        f"http://wizarr:{SECRET}@abs.lan:13378/api/items/li_1/cover",
        f"http://wizarr:{SECRET}@abs.lan:13378/api/items/li_1/cover?width=400",
        "http://abs.lan:13378/api/items/li_1/cover",
        "http://abs.lan:13378/api/items/li_1/cover?width=400",
    ),
    # The parameters of other sites, and values that are not text, stay.
    (
        "https://www.gravatar.com/avatar/abc?s=200&d=mm",
        b"http://h/a?api_key=k",
        "https://www.gravatar.com/avatar/abc?s=200&d=mm",
        b"http://h/a?api_key=k",
    ),
    # Clean values do not change.
    (
        "https://cdn.example.com/podcast.jpg",
        "https://cdn.example.com/podcast.jpg?width=400",
        "https://cdn.example.com/podcast.jpg",
        "https://cdn.example.com/podcast.jpg?width=400",
    ),
    (None, None, None, None),
]


def _seed(conn, rows):
    """Add a Navidrome server (id 1) and one session row for each URL pair."""
    conn.execute(
        text(
            "INSERT INTO media_server (id, name, server_type, url, api_key,"
            " verified, created_at) VALUES (1, 'Navidrome', 'navidrome',"
            " 'http://navidrome.lan:4533', :key, 1, '2026-12-01')"
        ),
        {"key": SECRET},
    )
    for index, (artwork, thumbnail) in enumerate(rows, start=1):
        conn.execute(
            text(
                "INSERT INTO activity_session (id, server_id, session_id,"
                " user_name, media_title, started_at, active, artwork_url,"
                " thumbnail_url, created_at, updated_at) VALUES (:id, 1,"
                " :sid, 'alice', 'Song', '2026-12-01', 0, :artwork,"
                " :thumbnail, '2026-12-01', '2026-12-01')"
            ),
            {
                "id": index,
                "sid": f"s{index}",
                "artwork": artwork,
                "thumbnail": thumbnail,
            },
        )


def test_migration_scrubs_stored_credentials(engine):
    with engine.begin() as conn:
        _seed(conn, [(artwork, thumbnail) for artwork, thumbnail, _, _ in SEEDED_ROWS])

    upgrade(revision=REVISION)

    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT artwork_url, thumbnail_url FROM activity_session ORDER BY id")
        ).all()
        version = conn.execute(text("SELECT version_num FROM alembic_version")).one()

    assert version[0] == REVISION
    assert [tuple(row) for row in rows] == [
        (artwork, thumbnail) for _, _, artwork, thumbnail in SEEDED_ROWS
    ]
    # The downgrade changes nothing.
    downgrade(revision=PREVIOUS_HEAD)
    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).one()
        after_downgrade = conn.execute(
            text("SELECT artwork_url, thumbnail_url FROM activity_session ORDER BY id")
        ).all()
    assert version[0] == PREVIOUS_HEAD
    assert after_downgrade == rows

    # The migration and the application use the same rules.
    for artwork, thumbnail, expected_artwork, expected_thumbnail in SEEDED_ROWS:
        assert image_proxy.strip_url_credentials(artwork) == expected_artwork
        assert image_proxy.strip_url_credentials(thumbnail) == expected_thumbnail


def test_migration_keeps_a_row_that_it_cannot_change(engine, monkeypatch):
    migration = _migration_module()
    rules = migration.strip_url_credentials

    def strip(url, origin=None):
        if url == "odd value":
            raise RuntimeError("the rules cannot read this value")
        return rules(url, origin)

    monkeypatch.setattr(migration, "strip_url_credentials", strip)
    with engine.begin() as conn:
        _seed(conn, [("odd value", None), (f"http://jf.lan/a?api_key={SECRET}", None)])
        monkeypatch.setattr(migration, "op", SimpleNamespace(get_bind=lambda: conn))
        migration.upgrade()

    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT artwork_url FROM activity_session ORDER BY id")
        ).all()
    assert [row[0] for row in rows] == ["odd value", "http://jf.lan/a"]

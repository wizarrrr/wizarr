"""Remove media server credentials from stored artwork URLs

Remove the media server credentials from activity_session.artwork_url and
activity_session.thumbnail_url: X-Plex-Token, api_key and the other names of
ALWAYS_REMOVED_PARAMS, the Subsonic u, t, s and p, and URL user info. The
image proxy adds the credential again at fetch time.

The code of the rules is a copy of app.services.image_proxy
(strip_url_credentials and its helpers), so that the migration does not
change when the application changes. The tests run both on the same cases.
A row that the rules cannot change stays as it is, and the upgrade
continues.

Revision ID: 20261220_scrub_artwork_creds
Revises: 20261201_admin_session_token
Create Date: 2026-12-20 00:00:00.000000

"""

import logging
import re
from urllib.parse import quote, unquote_plus, urlsplit, urlunsplit

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261220_scrub_artwork_creds"
down_revision = "20261201_admin_session_token"
branch_labels = None
depends_on = None

BATCH_SIZE = 1000

logger = logging.getLogger(__name__)

# Parameter names that carry a credential. They are removed from each URL.
ALWAYS_REMOVED_PARAMS = frozenset(
    {
        "x-plex-token",
        "x-emby-token",
        "x-mediabrowser-token",
        "x-api-key",
        "api_key",
        "apikey",
        "access_token",
        "auth",
        "password",
    }
)
# Short names of the Subsonic API (Navidrome): u (user), t (md5 of password
# and salt), s (salt), p (password), and "token". Other sites use these names
# for other values (a Gravatar ?s=200), so they are removed only from a URL
# of the media server itself or of a Subsonic endpoint (/rest/<method>).
SERVER_REMOVED_PARAMS = frozenset({"u", "t", "s", "p", "token"})
CREDENTIAL_QUERY_PARAMS = ALWAYS_REMOVED_PARAMS | SERVER_REMOVED_PARAMS

_PARAM_SEPARATOR = re.compile(r"([&;])")
_SUBSONIC_PATH = re.compile(r"(?:^|/)rest/[^/;]+(?:;|$)", re.IGNORECASE)


def url_origin(url):
    """Return ``(scheme, hostname, port)`` of an HTTP(S) URL, or None."""
    try:
        parsed = urlsplit(url)
        scheme = parsed.scheme.lower()
        if scheme not in {"http", "https"} or parsed.hostname is None:
            return None
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        return None
    return (scheme, parsed.hostname.lower(), port)


def _param_name(piece):
    """The name of a parameter, as a server can read it, in lower case."""
    name = unquote_plus(piece.partition("=")[0]).partition("=")[0]
    return name.strip().removesuffix("[]").lower()


def _strip_params(params, removed, server_origin, on_server):
    """Return (params, changed) without the pieces named in *removed*."""
    tokens = _PARAM_SEPARATOR.split(params)
    kept, changed = [], False
    for index in range(0, len(tokens), 2):
        piece = tokens[index]
        if piece and _param_name(piece) in removed:
            changed = True
            continue
        name, equals, value = piece.partition("=")
        decoded = unquote_plus(value)
        if any(mark in decoded for mark in "?#;@"):
            # A URL inside a value, such as the url= of the Plex transcoder.
            clean, inner_changed = _strip(decoded, server_origin, on_server)
            if inner_changed:
                piece, changed = f"{name}{equals}{quote(clean, safe='')}", True
        separator = tokens[index - 1] if kept else ""
        kept.append(separator + piece)
    return "".join(kept), changed


def _strip(url, server_origin, on_server):
    """Return (url, changed). See strip_url_credentials."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        # Python cannot read this URL: keep only the part before its query.
        clean = re.split(r"[?#;]", url, maxsplit=1)[0]
        return clean, clean != url

    if parsed.netloc:
        on_server = server_origin is not None and url_origin(url) == server_origin
    removed = ALWAYS_REMOVED_PARAMS
    if on_server or _SUBSONIC_PATH.search(parsed.path):
        removed = CREDENTIAL_QUERY_PARAMS

    path, semicolon, path_params = parsed.path.partition(";")
    path_params, path_changed = _strip_params(
        path_params, removed, server_origin, on_server
    )
    query, query_changed = _strip_params(
        parsed.query, removed, server_origin, on_server
    )
    fragment = parsed.fragment
    names = {_param_name(piece) for piece in re.split(r"[?&;]", fragment) if piece}
    fragment_changed = bool(names & removed)
    netloc = parsed.netloc.rpartition("@")[2]

    if not (path_changed or query_changed or fragment_changed) and (
        netloc == parsed.netloc
    ):
        return url, False
    path = f"{path}{semicolon}{path_params}" if path_params else path
    fragment = "" if fragment_changed else fragment
    return urlunsplit((parsed.scheme, netloc, path, query, fragment)), True


def strip_url_credentials(url, server_origin=None):
    """Return the URL without credential parameters and user info.

    Use this before a media-server URL is stored or shown, for example the
    artwork URL of an activity session. *server_origin* is the url_origin()
    of the media server of the URL, if known. The names in
    ALWAYS_REMOVED_PARAMS go from each URL: from its query, its path
    parameters (";"), its fragment and a URL inside a parameter value. The
    names in SERVER_REMOVED_PARAMS go only from a URL of that server or of a
    Subsonic endpoint. The other parameters keep their encoding. A value that
    is not a string is returned unchanged.
    """
    if not url or not isinstance(url, str):
        return url
    return _strip(url, server_origin, on_server=False)[0]


def upgrade():
    conn = op.get_bind()
    tables = sa.inspect(conn).get_table_names()
    if "activity_session" not in tables:
        return
    server_url = (
        "(SELECT url FROM media_server WHERE media_server.id = s.server_id)"
        if "media_server" in tables
        else "NULL"
    )
    select = sa.text(
        f"SELECT s.id, s.artwork_url, s.thumbnail_url, {server_url}"
        " FROM activity_session AS s"
        " WHERE s.id > :last_id AND (s.artwork_url IS NOT NULL"
        " OR s.thumbnail_url IS NOT NULL) ORDER BY s.id LIMIT :limit"
    )
    update = sa.text(
        "UPDATE activity_session SET artwork_url = :artwork,"
        " thumbnail_url = :thumbnail WHERE id = :id"
    )

    last_id = 0
    while True:
        rows = conn.execute(select, {"last_id": last_id, "limit": BATCH_SIZE}).all()
        if not rows:
            break
        changes = []
        for row_id, artwork, thumbnail, url in rows:
            try:
                origin = url_origin(url) if isinstance(url, str) else None
                clean_artwork = strip_url_credentials(artwork, origin)
                clean_thumbnail = strip_url_credentials(thumbnail, origin)
            except Exception:
                logger.warning("Artwork URLs of activity session %s unchanged", row_id)
                continue
            if (clean_artwork, clean_thumbnail) != (artwork, thumbnail):
                changes.append(
                    {
                        "id": row_id,
                        "artwork": clean_artwork,
                        "thumbnail": clean_thumbnail,
                    }
                )
        if changes:
            conn.execute(update, changes)
        last_id = rows[-1][0]


def downgrade():
    # The removed credentials cannot come back, and nothing needs them.
    pass

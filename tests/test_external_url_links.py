"""Pages link a stored URL only when it is an http or https URL.

An admin can store any text as the external URL of a server or the URL of a
connection. A javascript: or data: URL in an href runs code when another
admin (or an invitee, on the done page) clicks the link.
"""

import pytest

from app.extensions import db
from app.models import Connection, MediaServer
from app.utils.urls import http_url

UNSAFE = [
    "javascript:alert(document.domain)",
    "JavaScript:alert(1)",
    "  javascript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "vbscript:msgbox(1)",
    "//evil.example/path",
    "ftp://files.example",
]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://watch.example.com", "https://watch.example.com"),
        ("HTTP://watch.example.com/x", "HTTP://watch.example.com/x"),
        ("  https://watch.example.com  ", "https://watch.example.com"),
        ("", None),
        (None, None),
        *[(url, None) for url in UNSAFE],
    ],
)
def test_http_url_keeps_only_http_and_https(value, expected):
    assert http_url(value) == expected


def _server(session, external_url):
    server = MediaServer(
        name="Link Server",
        server_type="jellyfin",
        url="http://jf.local",
        api_key="k",
        external_url=external_url,
        verified=True,
    )
    session.add(server)
    session.commit()
    return server


@pytest.mark.parametrize("url", UNSAFE)
def test_servers_page_does_not_link_an_unsafe_external_url(admin_client, session, url):
    _server(session, url)

    html = admin_client.get(
        "/settings/servers", headers={"HX-Request": "true"}
    ).get_data(as_text=True)

    assert "Link Server" in html
    assert 'href="javascript' not in html.lower()
    assert 'href="data:' not in html.lower()
    assert 'href="  javascript' not in html.lower()
    assert 'href="vbscript' not in html.lower()


def test_servers_page_links_an_https_external_url(admin_client, session):
    _server(session, "https://watch.example.com")

    html = admin_client.get(
        "/settings/servers", headers={"HX-Request": "true"}
    ).get_data(as_text=True)

    assert 'href="https://watch.example.com"' in html


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x"])
def test_server_create_refuses_an_unsafe_external_url(admin_client, session, url):
    response = admin_client.post(
        "/settings/servers/create",
        data={
            "server_name": "Bad Link",
            "server_type": "jellyfin",
            "server_url": "http://jf.local",
            "api_key": "k",
            "external_url": url,
        },
        headers={"HX-Request": "true"},
    )

    html = response.get_data(as_text=True)
    assert "External URL must start with http:// or https://" in html
    assert MediaServer.query.filter_by(name="Bad Link").first() is None


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x"])
def test_server_edit_refuses_an_unsafe_external_url(admin_client, session, url):
    server = _server(session, "https://watch.example.com")

    response = admin_client.post(
        f"/settings/servers/{server.id}/edit",
        data={
            "server_name": "Link Server",
            "server_type": "jellyfin",
            "server_url": "http://jf.local",
            "api_key": "k",
            "external_url": url,
        },
        headers={"HX-Request": "true"},
    )

    assert "External URL must start with http:// or https://" in response.get_data(
        as_text=True
    )
    db.session.expire_all()
    assert db.session.get(MediaServer, server.id).external_url == (
        "https://watch.example.com"
    )


@pytest.mark.parametrize("url", UNSAFE[:4])
def test_connections_page_does_not_link_an_unsafe_url(admin_client, session, url):
    server = _server(session, None)
    session.add(
        Connection(
            connection_type="overseerr",
            name="Bad Requests",
            url=url,
            media_server_id=server.id,
        )
    )
    session.commit()

    html = admin_client.get(
        "/settings/connections/", headers={"HX-Request": "true"}
    ).get_data(as_text=True)

    assert "Bad Requests" in html
    assert 'href="javascript' not in html.lower()
    assert 'href="data:' not in html.lower()
    assert 'href="  javascript' not in html.lower()

"""Invite and password reset links start with the public_url setting when it
is set, and with the admin's own address when it isn't."""

import re

import pytest

from app import create_app
from app.models import Invitation, MediaServer, PasswordResetToken, Settings, User
from app.services.password_reset import create_reset_token
from app.services.public_url import parse_public_url
from tests.conftest import TestConfig

PUBLIC = "https://join.example.com"
HX = {"HX-Request": "true", "HX-Current-URL": "http://wizarr.lan:5690/invites"}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://join.example.com/", PUBLIC),
        ("http://192.168.1.10:5690", "http://192.168.1.10:5690"),
        ("https://example.com/wizarr/", "https://example.com/wizarr"),
    ],
)
def test_parse_accepts_an_address(value, expected):
    assert parse_public_url(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "join.example.com",
        "javascript:alert(1)",
        "https://u:p@x.com",
        "https://x.com/?a=1",
    ],
)
def test_parse_refuses_anything_else(value):
    with pytest.raises(ValueError):
        parse_public_url(value)


def _set_public_url(session):
    session.add(Settings(key="public_url", value=PUBLIC))
    session.commit()


def _server(session, server_type="plex"):
    server = MediaServer(
        name="Server", server_type=server_type, url="http://media", api_key="k"
    )
    session.add(server)
    session.commit()
    return server


@pytest.mark.parametrize("public", [True, False])
def test_new_invite_link(admin_client, session, public):
    if public:
        _set_public_url(session)
    response = admin_client.post(
        "/invite",
        data={"server_ids": str(_server(session).id), "expires": "never"},
        headers=HX,
    )
    base = PUBLIC if public else "http://wizarr.lan:5690"
    code = Invitation.query.one().code
    assert f"{base}/j/{code}" in response.get_data(as_text=True)


class TrustedProxyConfig(TestConfig):
    TRUST_PROXY_HEADERS = True


@pytest.fixture(scope="module")
def trusted_app(app):
    """An app behind a trusted proxy, with the database of the session app."""
    return create_app(TrustedProxyConfig)  # type: ignore[arg-type]


def _new_link(app, admin, session, base_url, headers) -> str:
    """Create an invitation and return the address that its link starts with."""
    client = app.test_client()
    with client.session_transaction(base_url=base_url) as sess:
        sess["_user_id"] = admin.get_id()
        sess["_fresh"] = True
    page = client.post(
        "/invite",
        base_url=base_url,
        data={"server_ids": str(_server(session).id), "expires": "never"},
        headers={"HX-Request": "true", **headers},
    ).get_data(as_text=True)
    link = re.search(r'id="link"[^>]*value="([^"]*)"', page)
    assert link
    return link[1].removesuffix(f"/j/{Invitation.query.one().code}")


@pytest.mark.parametrize(
    "current_url",
    [None, "", "null", "about:blank", "/admin", "javascript:alert(1)", "http://["],
)
def test_new_link_without_a_usable_browser_address(
    app, admin_user, session, current_url
):
    """A proxy can remove HX-Current-URL. Then the request gives the address."""
    headers = {} if current_url is None else {"HX-Current-URL": current_url}
    base = _new_link(app, admin_user, session, "http://wizarr.lan:5690", headers)
    assert base == "http://wizarr.lan:5690"


def test_new_link_does_not_show_the_password_of_the_browser_address(
    app, admin_user, session
):
    headers = {"HX-Current-URL": "https://me:secret@wizarr.lan/admin"}
    base = _new_link(app, admin_user, session, "http://wizarr.lan", headers)
    assert base == "https://wizarr.lan"


FORWARDED = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "join.example.com"}


@pytest.mark.parametrize(
    ("proxy_headers", "current_url", "expected"),
    [
        # The proxy tells the public host: a page of another host does not count.
        (FORWARDED, "https://other.example.net/admin", PUBLIC),
        # The same host: the browser knows the port that the proxy does not send.
        (FORWARDED, f"{PUBLIC}:8443/admin", f"{PUBLIC}:8443"),
        # The proxy does not tell the host: only the browser knows it.
        ({"X-Forwarded-Proto": "https"}, f"{PUBLIC}/admin", PUBLIC),
        (FORWARDED, None, PUBLIC),
    ],
)
def test_new_link_behind_a_trusted_proxy(
    trusted_app, admin_user, session, proxy_headers, current_url, expected
):
    headers = dict(proxy_headers)
    if current_url:
        headers["HX-Current-URL"] = current_url
    assert (
        _new_link(trusted_app, admin_user, session, "http://wizarr:5690", headers)
        == expected
    )


def test_new_link_behind_a_proxy_that_is_not_trusted(app, admin_user, session):
    """The request has the internal address, so the browser gives the address."""
    headers = {**FORWARDED, "HX-Current-URL": f"{PUBLIC}/admin"}
    assert (
        _new_link(app, admin_user, session, "http://127.0.0.1:5690", headers) == PUBLIC
    )


def test_copy_link_buttons_use_the_public_address(admin_client, session):
    _set_public_url(session)
    invitation = Invitation(code="COPYME01", used=False)
    invitation.servers.append(_server(session))
    session.add(invitation)
    session.commit()

    table = admin_client.post("/invite/table").get_data(as_text=True)

    assert f'data-base="{PUBLIC}"' in table
    assert 'data-path="/j/COPYME01"' in table


@pytest.mark.parametrize(
    ("public", "existing"), [(True, False), (True, True), (False, True)]
)
def test_reset_link(admin_client, session, public, existing):
    if public:
        _set_public_url(session)
    user = User(
        username="resetme",
        email="resetme@example.com",
        token="resetme-token",
        code="RESETME",
        server_id=_server(session, "jellyfin").id,
    )
    session.add(user)
    session.commit()

    if existing:
        create_reset_token(user.id)
        response = admin_client.get(f"/users/{user.id}/reset-password-modal")
    else:
        response = admin_client.post(f"/users/{user.id}/generate-reset-link")

    base = PUBLIC if public else "http://localhost"
    code = PasswordResetToken.query.filter_by(user_id=user.id).one().code
    assert f'value="{base}/reset/{code}"' in response.get_data(as_text=True)


@pytest.mark.parametrize(
    ("value", "saved"),
    [(" https://join.example.com/ ", PUBLIC), ("", ""), ("https://x.com/?a=1", None)],
)
def test_settings_page_saves_the_address(admin_client, session, value, saved):
    response = admin_client.post(
        "/settings/general",
        data={"server_name": "Wizarr", "expiry_action": "delete", "public_url": value},
        headers={"HX-Request": "true"},
    )

    setting = Settings.query.filter_by(key="public_url").first()
    assert (setting.value if setting else None) == saved
    if saved is None:
        assert "Use an address like" in response.get_data(as_text=True)

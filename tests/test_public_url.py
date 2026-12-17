"""Invite and password reset links start with the public_url setting when it
is set, and with the admin's own address when it isn't."""

import pytest

from app.models import Invitation, MediaServer, PasswordResetToken, Settings, User
from app.services.password_reset import create_reset_token
from app.services.public_url import parse_public_url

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


def test_copy_link_buttons_use_the_public_address(admin_client, session):
    _set_public_url(session)
    invitation = Invitation(code="COPYME01", used=False)
    invitation.servers.append(_server(session))
    session.add(invitation)
    session.commit()

    page = admin_client.get("/invites", headers={"HX-Request": "true"})
    table = admin_client.post("/invite/table")

    for response in (page, table):
        assert f'"{PUBLIC}" || window.location.origin' in response.get_data(
            as_text=True
        )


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

"""Invite and password reset links start with the public_url setting when it
is set, and with the admin's own address when it isn't."""

import re

import pytest

from app import create_app
from app.blueprints.webauthn.routes import get_rp_config
from app.models import (
    Invitation,
    MediaServer,
    PasswordResetToken,
    Settings,
    User,
    WizardBundle,
    WizardBundleStep,
    WizardStep,
)
from app.services.password_reset import create_reset_token
from app.services.public_url import parse_public_url
from tests.conftest import TestConfig

PUBLIC = "https://join.example.com"
LOCAL = "http://localhost"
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


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (f"  {PUBLIC}//\n", PUBLIC),
        ("http://wizarr", "http://wizarr"),
        ("http://my_nas.local:5690/", "http://my_nas.local:5690"),
        ("http://[fd00::1]:5690/", "http://[fd00::1]:5690"),
        ("http://[::1]", "http://[::1]"),
        ("https://xn--jin-tna.example", "https://xn--jin-tna.example"),
        ("https://jöin.example", "https://jöin.example"),
        # Capital letters mean the same in the scheme and the host, not in a path.
        ("HTTPS://Join.Example.COM:443/Wizarr/", f"{PUBLIC}:443/Wizarr"),
        ("https://example.com/a/b%20c", "https://example.com/a/b%20c"),
        # An empty query or fragment has no meaning.
        (f"{PUBLIC}/?", PUBLIC),
        (f"{PUBLIC}/#", PUBLIC),
    ],
)
def test_parse_cleans_an_address(value, expected):
    assert parse_public_url(value) == expected


NOT_CORRECT = "This address is not correct. Use an address like https://join."
ONLY_THE_ADDRESS = "Give only the address, not a full link. Use an address like "


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("", NOT_CORRECT),
        ("ftp://join.example.com", NOT_CORRECT),
        ("//join.example.com", NOT_CORRECT),
        ("https:join.example.com", NOT_CORRECT),
        ("https:///wizarr", NOT_CORRECT),
        ("https://:5690", NOT_CORRECT),
        ("https://join.exa mple.com", NOT_CORRECT),
        ("https://join.example.com/a\tb", NOT_CORRECT),
        ("https://join.exa\nmple.com", NOT_CORRECT),
        ("https://join.example.com/\x00", NOT_CORRECT),
        ("https://join.example\u200b.com", NOT_CORRECT),
        ("https://join.example.com\\@evil.example", NOT_CORRECT),
        ('https://join.example.com/"onclick="x', NOT_CORRECT),
        ("https://join.example.com/'x", NOT_CORRECT),
        ("https://join.example.com/<b>", NOT_CORRECT),
        ("https://join.example.com”", NOT_CORRECT),
        ("https://join.example.com/%zz", NOT_CORRECT),
        ("https://join..example.com", NOT_CORRECT),
        ("https://-join.example.com", NOT_CORRECT),
        ("https://join.example.com,other.example.com", NOT_CORRECT),
        ("http://192.168.1.500:5690", NOT_CORRECT),
        ("http://192.168.1", NOT_CORRECT),
        ("http://fd00::1", NOT_CORRECT),
        ("http://[fd00::1", NOT_CORRECT),
        ("http://[fd00::zz]", NOT_CORRECT),
        ("http://[1.2.3.4]", NOT_CORRECT),
        ("http://x[fd00::1]", NOT_CORRECT),
        ("https://join.example.com:", "The port must be a number from 1 to 65535."),
        ("https://join.example.com:0", "The port must be a number from 1 to 65535."),
        ("https://join.example.com:65536", "The port must be a number from 1 to"),
        ("https://join.example.com:56a", "The port must be a number from 1 to"),
        ("http://[::1]:x", "The port must be a number from 1 to 65535."),
        ("https://me@join.example.com", "Remove the user name and the password from"),
        (
            "https://me:pw@join.example.com",
            "Remove the user name and the password from",
        ),
        (f"{PUBLIC}/j/ABC123", f"{ONLY_THE_ADDRESS}{PUBLIC}."),
        (f"{PUBLIC}/admin", f"{ONLY_THE_ADDRESS}{PUBLIC}."),
        (f"{PUBLIC}/admin#settings", f"{ONLY_THE_ADDRESS}{PUBLIC}."),
        (f"{PUBLIC}/#settings", f"{ONLY_THE_ADDRESS}{PUBLIC}."),
        (f"{PUBLIC}/login?next=%2F", f"{ONLY_THE_ADDRESS}{PUBLIC}."),
        (
            "https://example.com/wizarr/j/ABC123",
            f"{ONLY_THE_ADDRESS}https://example.com/wizarr.",
        ),
    ],
)
def test_parse_tells_what_is_wrong(app, value, message):
    with app.test_request_context(), pytest.raises(ValueError) as error:
        parse_public_url(value)
    assert str(error.value).startswith(message)


def _set_public_url(session, value=PUBLIC):
    session.add(Settings(key="public_url", value=value))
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


def _signed_in(app, admin, base_url):
    client = app.test_client()
    with client.session_transaction(base_url=base_url) as sess:
        sess["_user_id"] = admin.get_id()
        sess["_fresh"] = True
    return client


def _new_link(app, admin, session, base_url, headers) -> str:
    """Create an invitation and return the address that its link starts with."""
    page = (
        _signed_in(app, admin, base_url)
        .post(
            "/invite",
            base_url=base_url,
            data={"server_ids": str(_server(session).id), "expires": "never"},
            headers={"HX-Request": "true", **headers},
        )
        .get_data(as_text=True)
    )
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


def _setup_links(client, session, **request_args) -> list[str]:
    """The links to copy on step 4 and step 5 of the setup wizard."""
    invitation = Invitation(code="FIRST001", used=False)
    invitation.servers.append(_server(session))
    session.add(invitation)
    session.commit()

    step_4 = client.get("/setup/invite?created=FIRST001", **request_args)
    step_5 = client.get("/setup/done", **request_args)
    return [
        re.findall(pattern, response.get_data(as_text=True))[0]
        for pattern, response in (
            (r'id="link"[^>]*value="([^"]*)"', step_4),
            (r'data-copy="([^"]*)"', step_5),
        )
    ]


@pytest.mark.parametrize(("public", "base"), [(True, PUBLIC), (False, LOCAL)])
def test_setup_wizard_links(admin_client, session, public, base):
    if public:
        _set_public_url(session)
    assert _setup_links(admin_client, session) == [f"{base}/j/FIRST001"] * 2


def _public_guide(session) -> int:
    bundle = WizardBundle(name="Guide", is_public=True)
    step = WizardStep(
        server_type="custom", category="post_invite", position=0, markdown="Hello"
    )
    session.add_all([bundle, step])
    session.flush()
    session.add(WizardBundleStep(bundle_id=bundle.id, step_id=step.id, position=0))
    session.commit()
    return bundle.id


def test_copy_button_of_a_public_guide(admin_client, session):
    path = f"/wizard/guide/{_public_guide(session)}/0"
    url = "/settings/wizard/bundles"

    page = admin_client.get(url, headers=HX).get_data(as_text=True)
    assert f'data-copy-path="{path}"' in page

    _set_public_url(session)
    page = admin_client.get(url, headers=HX).get_data(as_text=True)
    assert f'data-copy="{PUBLIC}{path}"' in page
    assert "data-copy-path" not in page


def test_links_have_the_folder_of_the_public_address_one_time(
    trusted_app, admin_user, session
):
    """The proxy also tells the folder, so url_for() gives it too."""
    public = "https://example.com/wizarr"
    _set_public_url(session, public)
    guide_id = _public_guide(session)
    client = _signed_in(trusted_app, admin_user, "http://wizarr:5690")
    proxy = {**FORWARDED, "X-Forwarded-Prefix": "/wizarr"}

    links = _setup_links(client, session, base_url="http://wizarr:5690", headers=proxy)
    assert links == [f"{public}/j/FIRST001"] * 2

    page = client.get(
        "/settings/wizard/bundles",
        base_url="http://wizarr:5690",
        headers={**HX, **proxy},
    ).get_data(as_text=True)
    assert f'data-copy="{public}/wizard/guide/{guide_id}/0"' in page


def test_the_page_shows_the_stored_address_after_a_save(admin_client, session):
    page = admin_client.post(
        "/settings/general",
        data={
            "server_name": "W",
            "expiry_action": "delete",
            "join_email": "required",
            "public_url": "HTTPS://Join.example.com/",
        },
        headers={"HX-Request": "true"},
    ).get_data(as_text=True)
    field = re.search(r'<input[^>]*name="public_url"[^>]*>', page)
    assert field
    assert f'value="{PUBLIC}"' in field[0]


def test_the_public_address_does_not_change_the_sign_in_origin(
    app, admin_client, session
):
    admin_client.post(
        "/settings/general",
        data={"server_name": "W", "expiry_action": "delete", "public_url": PUBLIC},
        headers={"HX-Request": "true"},
    )
    assert Settings.query.filter_by(key="public_url").one().value == PUBLIC

    with app.test_request_context(base_url="https://home.example.org"):
        rp_id, _name, origin = get_rp_config()
    assert (rp_id, origin) == ("home.example.org", "https://home.example.org")


REFUSED = "https://join.example.com/j/ABC123"


def test_a_refused_address_keeps_the_text_and_the_stored_value(admin_client, session):
    _set_public_url(session)
    page = admin_client.post(
        "/settings/general",
        data={
            "server_name": "New name",
            "expiry_action": "delete",
            "public_url": REFUSED,
        },
        headers={"HX-Request": "true"},
    ).get_data(as_text=True)

    field = re.search(r'<input[^>]*name="public_url"[^>]*>', page)
    assert field
    assert f'value="{REFUSED}"' in field[0]
    assert 'aria-invalid="true"' in field[0]
    assert "Give only the address" in page
    values = dict(session.query(Settings.key, Settings.value))
    assert values == {"public_url": PUBLIC}

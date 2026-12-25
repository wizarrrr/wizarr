"""A visitor gets the external URL for the address on which Wizarr is open."""

import json

import pytest

from app.extensions import db
from app.models import Invitation, MediaServer, Settings
from app.services import server_address

MAIN = "https://media.example.com"
VPN = "https://media.vpn.example.com"


def _server(session, urls=None, external_url=MAIN, server_type="jellyfin"):
    server = MediaServer(
        name="Films",
        server_type=server_type,
        url="http://internal:8096",
        api_key="k",
        external_url=external_url,
        verified=True,
    )
    session.add(server)
    session.flush()
    server_address.store(server.id, urls or {})
    session.commit()
    return server


def _form(server=None, **more):
    return {
        "server_name": "Films",
        "server_type": "jellyfin",
        "server_url": "http://internal:8096",
        "api_key": "k",
        "external_url": MAIN,
        **more,
    }


# --- the field ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, {}),
        ("", {}),
        (" \n\n ", {}),
        ("join.vpn.example.com = " + VPN, {"join.vpn.example.com": VPN}),
        ("Join.VPN.example.com=" + VPN, {"join.vpn.example.com": VPN}),
        ("https://join.vpn.example.com/ = " + VPN, {"join.vpn.example.com": VPN}),
        ("https://join.example.com:443 = " + VPN, {"join.example.com": VPN}),
        # A browser sends no standard port, and an international name in ASCII.
        ("join.example.com:443 = " + VPN, {"join.example.com": VPN}),
        ("jöin.example = " + VPN, {"xn--jin-sna.example": VPN}),
        ("192.168.1.5:5690 = " + VPN, {"192.168.1.5:5690": VPN}),
        ("[fd00::1]:5690 = " + VPN, {"[fd00::1]:5690": VPN}),
        ("a.example = https://x.example/?a=b", {"a.example": "https://x.example/?a=b"}),
        (
            f"a.example = {MAIN}\r\nb.example = {VPN}",
            {"a.example": MAIN, "b.example": VPN},
        ),
    ],
)
def test_parse_lines(app, text, expected):
    with app.test_request_context():
        assert server_address.parse_lines(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "join.example.com",
        "= https://media.example.com",
        "join.example.com = media.example.com",
        "join.example.com = javascript:alert(1)",
        "join.example.com:port = https://media.example.com",
        "user@join.example.com = https://media.example.com",
        "two words = https://media.example.com",
        "*.example.com = https://media.example.com",
        "join..example.com = https://media.example.com",
        f"a.example = {MAIN}\nA.example = {VPN}",
    ],
)
def test_parse_lines_refuses_a_line_that_is_not_correct(app, text):
    with app.test_request_context(), pytest.raises(ValueError):
        server_address.parse_lines(text)


# --- the choice --------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("join.vpn.example.com", VPN),
        ("JOIN.vpn.example.com", VPN),
        ("join.vpn.example.com:8443", VPN),
        ("192.168.1.5:5690", "http://192.168.1.5:8096"),
        ("192.168.1.5:80", MAIN),
        ("join.example.com", MAIN),
        ("vpn.example.com", MAIN),
        ("[fd00::1]:5690", "http://[fd00::1]:8096"),
    ],
)
def test_the_address_of_the_request_selects_the_url(app, session, host, expected):
    server = _server(
        session,
        {
            "join.vpn.example.com": VPN,
            "192.168.1.5:5690": "http://192.168.1.5:8096",
            "[fd00::1]": "http://[fd00::1]:8096",
        },
    )
    with app.test_request_context(headers={"Host": host}):
        assert server_address.external_url_for_visitor(server) == expected


def test_without_other_urls_the_external_url_stays(app, session):
    server = _server(session, external_url=None)
    with app.test_request_context(headers={"Host": "join.vpn.example.com"}):
        assert server_address.external_url_for_visitor(server) is None


def test_a_stored_value_that_is_not_json_does_not_break_a_page(app, session):
    server = _server(session)
    session.add(Settings(key=server_address.SETTING_KEY, value="{"))
    session.commit()
    with app.test_request_context():
        assert server_address.external_url_for_visitor(server) == MAIN


# --- the pages ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "expected", "other"),
    [("join.vpn.example.com", VPN, MAIN), ("join.example.com", MAIN, VPN)],
)
@pytest.mark.parametrize("server_type", ["jellyfin", "plex"])
def test_the_done_page_and_the_login_link(
    client, session, server_type, host, expected, other
):
    server = _server(session, {"join.vpn.example.com": VPN}, server_type=server_type)
    invitation = Invitation(code="ADDRESS123", used=False, unlimited=True)
    invitation.servers.append(server)
    session.add(invitation)
    session.commit()
    base = f"http://{host}"
    with client.session_transaction(base_url=base) as sess:
        sess["wizarr_invite_code"] = "ADDRESS123"
        sess["wizard_access"] = "ADDRESS123"

    response = client.get("/wizard/complete", base_url=base)

    html = response.get_data(as_text=True)
    assert f'href="{expected}"' in html
    assert other not in html
    cookies = [
        c for c in response.headers.getlist("Set-Cookie") if "media_server_url" in c
    ]
    assert len(cookies) == 1
    assert expected in cookies[0]


@pytest.mark.parametrize(
    ("host", "expected"), [("join.vpn.example.com", VPN), ("join.example.com", MAIN)]
)
def test_the_values_of_the_steps(app, session, host, expected):
    from app.blueprints.wizard.routes import _get_server_context, _settings

    _server(session, {"join.vpn.example.com": VPN})
    with app.test_request_context(headers={"Host": host}):
        context = _get_server_context("jellyfin")
        assert context["external_url"] == context["server_url"] == expected
        settings = _settings()
        assert settings["external_url"] == settings["server_url"] == expected


def test_the_steps_do_not_get_the_lists_that_only_wizarr_reads(app, session):
    """A step that an admin imported can show each value that it gets."""
    from app.blueprints.wizard.routes import _settings
    from app.services import cwng_unseen, left_out_accounts

    keys = {
        cwng_unseen.SETTING_KEY,
        left_out_accounts.SETTING_KEY,
        server_address.SETTING_KEY,
    }
    session.add_all([Settings(key=key, value="{}") for key in keys])
    session.add(Settings(key="discord_id", value="1"))
    session.commit()

    with app.test_request_context():
        settings = _settings()

    assert settings["discord_id"] == "1"
    assert not keys & settings.keys()


# --- the server form ---------------------------------------------------------


def test_edit_shows_saves_and_removes_the_urls(admin_client, session):
    server = _server(session, {"join.vpn.example.com": VPN})
    url = f"/settings/servers/{server.id}/edit"

    assert f"join.vpn.example.com = {VPN}" in admin_client.get(url).get_data(
        as_text=True
    )

    admin_client.post(url, data=_form(external_urls_by_address=f"new.example = {VPN}"))
    assert server_address.as_lines(server.id) == f"new.example = {VPN}"

    admin_client.post(url, data=_form(external_urls_by_address=""))
    assert server_address.as_lines(server.id) == ""


def test_edit_without_the_field_keeps_the_urls(admin_client, session):
    server = _server(session, {"join.vpn.example.com": VPN})

    admin_client.post(f"/settings/servers/{server.id}/edit", data=_form())

    assert server_address.as_lines(server.id) == f"join.vpn.example.com = {VPN}"


def test_edit_refuses_a_wrong_line_and_shows_it_again(admin_client, session):
    server = _server(session, {"join.vpn.example.com": VPN})

    response = admin_client.post(
        f"/settings/servers/{server.id}/edit",
        data=_form(server_name="New name", external_urls_by_address="wrong line"),
    )

    html = response.get_data(as_text=True)
    assert "This line is not correct: wrong line." in html
    assert ">wrong line</textarea>" in html
    db.session.expire_all()
    assert db.session.get(MediaServer, server.id).name == "Films"
    assert server_address.as_lines(server.id) == f"join.vpn.example.com = {VPN}"


def test_a_deleted_server_leaves_no_urls(admin_client, session):
    server = _server(session, {"join.vpn.example.com": VPN})
    other = _server(session, {"join.vpn.example.com": MAIN})

    admin_client.delete(f"/settings/servers/?delete={server.id}")

    stored = Settings.query.filter_by(key=server_address.SETTING_KEY).one().value
    assert list(json.loads(stored)) == [str(other.id)]


def test_a_new_server_does_not_get_the_urls_of_an_old_id(app, session, monkeypatch):
    from app.services import server_form

    monkeypatch.setattr(server_form, "list_users_for_server", lambda server: [])
    next_id = (db.session.query(db.func.max(MediaServer.id)).scalar() or 0) + 1
    server_address.store(next_id, {"join.vpn.example.com": VPN})
    session.commit()

    with app.test_request_context():
        server = server_form.create_server(_form())
        assert server.id == next_id
        assert server_address.as_lines(server.id) == ""
        filled = server_form.create_server(
            _form(external_urls_by_address=f"a.example = {VPN}")
        )
        assert server_address.as_lines(filled.id) == f"a.example = {VPN}"

"""The People area, the person page, the "Needs you" card and the old URLs.

People joins the members, the invitations and the expired users in three
tabs. The person page replaces the user details, edit and nickname modals.
"""

import datetime
import re

import pytest

from app.models import ExpiredUser, Identity, Invitation, MediaServer, User

HX = {"HX-Request": "true"}
NOW = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


def _server(session, name="Jelly", server_type="jellyfin"):
    server = MediaServer(
        name=name, server_type=server_type, url="http://srv.local", api_key="k"
    )
    session.add(server)
    session.commit()
    return server


def _user(session, server, username, *, days=None, **fields):
    user = User(
        token=f"t-{username}",
        username=username,
        email=f"{username}@example.com",
        code="None",
        server_id=server.id,
        expires=NOW + datetime.timedelta(days=days) if days is not None else None,
        **fields,
    )
    session.add(user)
    session.commit()
    return user


def _current_tab(body: str) -> str:
    match = re.search(r'<a href="(#\w+)"[^>]*aria-current="page"', body)
    assert match, "no current tab"
    return match.group(1)


# ─── People tabs ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("url", "tab"),
    [("/users", "#users"), ("/invites", "#invites"), ("/expired-users", "#expired")],
)
def test_each_people_tab_marks_itself_current(admin_client, session, url, tab):
    body = admin_client.get(url, headers=HX).get_data(as_text=True)

    assert _current_tab(body) == tab
    for other in ("#users", "#invites", "#expired"):
        assert f'hx-push-url="{other}"' in body


def test_people_tabs_show_the_counts(admin_client, session):
    server = _server(session)
    _user(session, server, "amy")
    _user(session, server, "bob")
    session.add(Invitation(code="COUNT1", used=False, unlimited=False))
    session.add(ExpiredUser(original_user_id=99, username="gone", expired_at=NOW))
    session.commit()

    body = admin_client.get("/users", headers=HX).get_data(as_text=True)
    counts = re.findall(
        r'hx-push-url="(#\w+)"[^>]*>\s*\w+\s*<span[^>]*>(\d+)</span>', body
    )

    assert dict(counts) == {"#users": "2", "#invites": "1", "#expired": "1"}


@pytest.mark.parametrize(
    ("url", "hash_"),
    [("/users", "#users"), ("/invites", "#invites"), ("/expired-users", "#expired")],
)
def test_people_tabs_without_htmx_go_to_the_admin_shell(admin_client, url, hash_):
    response = admin_client.get(url)

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin" + hash_)


def test_members_table_shows_the_status_of_each_person(admin_client, session):
    server = _server(session)
    _user(session, server, "soon", days=2)
    _user(session, server, "gone", days=-1)
    _user(session, server, "off", is_disabled=True)
    _user(session, server, "fine")

    body = admin_client.get("/users/table").get_data(as_text=True)

    def status(name):
        row = re.search(rf"data-person-name>{name}</a>.*?</tr>", body, re.S)
        assert row, name
        words = r"Expiring soon|Expired|Disabled|Active"
        return set(re.findall(rf"</span>\s*({words})\s*</span>", row.group(0)))

    assert status("soon") == {"Expiring soon"}
    assert status("gone") == {"Expired"}
    assert status("off") == {"Disabled"}
    assert status("fine") == {"Active"}


def test_a_new_invitation_refreshes_the_invitations_table(admin_client, session):
    server = _server(session)

    response = admin_client.post(
        "/invite",
        data={"server_ids": str(server.id), "expires": "day"},
        headers={**HX, "HX-Current-URL": "http://wizarr.local/admin#invites"},
    )

    assert response.status_code == 200
    assert response.headers["HX-Trigger"] == "refreshInviteTable"
    assert "http://wizarr.local/j/" in response.get_data(as_text=True)


# ─── Person page ─────────────────────────────────────────────────────────


def test_person_page_joins_details_edit_and_nickname(admin_client, session):
    server = _server(session)
    user = _user(session, server, "pat", days=30, notes="Likes jazz")
    identity = Identity(primary_email=user.email, nickname="Patty")
    session.add(identity)
    user.identity = identity
    session.commit()

    body = admin_client.get(f"/user/{user.id}", headers=HX).get_data(as_text=True)

    assert 'id="person-page"' in body
    assert ">Patty</h1>" in body
    assert "Likes jazz" in body
    assert f"/user/{user.id}/nickname" in body
    assert f"/users/{user.id}/delete-modal" in body
    assert f"/users/{user.id}/reset-password-modal" in body  # a Jellyfin account
    assert f'id="expires_{user.id}"' in body
    assert 'hx-trigger="closeModal from:body"' in body


def test_person_page_reads_only_the_database(admin_client, session, monkeypatch):
    """The page must not call the media server, as the old details modal did."""
    server = _server(session)
    user = _user(session, server, "quiet")

    import requests

    calls: list[str] = []

    def no_client(server, *args, **kwargs):
        calls.append(f"client for {server.name}")
        raise AssertionError("the person page called a media server")

    def no_request(self, method, url, *args, **kwargs):
        calls.append(f"{method} {url}")
        raise AssertionError("the person page sent an HTTP request")

    # The real client factory (the route and the services import it from
    # here when they run) and the HTTP layer of every media client.
    monkeypatch.setattr(
        "app.services.media.service.get_client_for_media_server", no_client
    )
    monkeypatch.setattr(requests.Session, "request", no_request)

    response = admin_client.get(f"/user/{user.id}", headers=HX)

    assert response.status_code == 200
    assert calls == []


def test_person_page_without_htmx_goes_to_its_hash(admin_client, session):
    user = _user(session, _server(session), "deep")

    response = admin_client.get(f"/user/{user.id}")

    assert response.status_code == 302
    assert response.headers["Location"].endswith(f"/admin#user/{user.id}")


def test_old_user_details_url_goes_to_the_person_page(admin_client, session):
    user = _user(session, _server(session), "old")

    response = admin_client.get(f"/user/{user.id}/details", headers=HX)

    assert response.status_code == 302
    assert response.headers["Location"].endswith(f"/user/{user.id}")
    assert admin_client.get("/user/999999/details").status_code == 404


def test_person_page_needs_a_signed_in_admin(client, session):
    user = _user(session, _server(session), "private")

    response = client.get(f"/user/{user.id}", headers=HX)

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


# ─── Needs you ───────────────────────────────────────────────────────────


@pytest.fixture
def no_health(monkeypatch):
    monkeypatch.setattr("app.services.media.service.get_cached_server_health", dict)


def _needs_you(client) -> str:
    return client.get("/needs-you-card").get_data(as_text=True)


def test_needs_you_is_empty_when_nothing_needs_the_admin(
    admin_client, session, no_health
):
    # Without a media server, the card offers to finish the setup wizard.
    session.add(MediaServer(name="J", server_type="jellyfin", url="http://j.lan"))
    session.commit()

    assert "Needs you" not in _needs_you(admin_client)


def test_needs_you_lists_offline_servers(admin_client, session, monkeypatch):
    health = {
        1: {"server_name": "Down", "server_type": "plex", "error": "refused"},
        2: {"server_name": "Up", "server_type": "jellyfin", "server_stats": {"v": 1}},
    }
    monkeypatch.setattr(
        "app.services.media.service.get_cached_server_health", lambda: health
    )

    body = _needs_you(admin_client)

    assert body.count('data-needs-you="server-offline"') == 1
    assert "Down" in body and "refused" in body
    assert "Up" not in body


def test_needs_you_reads_an_old_health_result_and_checks_no_server(
    admin_client, session, monkeypatch
):
    # The card refreshes every minute: it must not contact the servers, also
    # when the cached result is older than the health cache TTL.
    from time import monotonic

    from app.services.media import service

    server = _server(session)
    monkeypatch.setitem(
        service._health_cache,
        server.id,
        {
            "timestamp": monotonic() - 3600,
            "fingerprint": service._health_fingerprint(server),
            "data": {
                "server_name": server.name,
                "server_type": server.server_type,
                "error": "Connection refused",
            },
        },
    )

    def no_check(*args, **kwargs):
        raise AssertionError("Needs you started a health check")

    monkeypatch.setattr(service, "_fetch_server_health", no_check)
    monkeypatch.setattr(service, "check_server_connection", no_check)

    body = _needs_you(admin_client)

    assert 'data-needs-you="server-offline"' in body
    assert "Connection refused" in body


def test_server_health_card_asks_needs_you_to_load_again(admin_client, monkeypatch):
    monkeypatch.setattr(
        "app.services.media.service.get_all_server_health", lambda **kw: {}
    )
    monkeypatch.setattr("app.blueprints.admin.routes.get_now_playing_all_servers", list)

    response = admin_client.get("/server-health-card")

    assert response.headers.get("HX-Trigger") == "serverHealthChecked"
    home = admin_client.get("/home", headers={"HX-Request": "true"}).get_data(
        as_text=True
    )
    assert "serverHealthChecked from:body" in home


def test_needs_you_lists_users_that_expire_this_week(admin_client, session, no_health):
    server = _server(session)
    _user(session, server, "leaving", days=3)
    _user(session, server, "staying", days=30)
    _user(session, server, "disabled-soon", days=2, is_disabled=True)

    body = _needs_you(admin_client)

    assert 'data-needs-you="expiring-users"' in body
    assert "1 user expiring within the next week" in body
    assert "leaving" in body and "staying" not in body
    assert "disabled-soon" not in body


def test_needs_you_lists_unused_invitations_that_end_or_ended(
    admin_client, session, no_health
):
    def invite(code, hours, **fields):
        fields.setdefault("used", False)
        session.add(
            Invitation(
                code=code,
                unlimited=fields.pop("unlimited", False),
                expires=NOW + datetime.timedelta(hours=hours),
                **fields,
            )
        )

    invite("ENDSOON", 10)
    invite("LATER", 24 * 5)
    invite("USEDUP", 10, used=True)
    invite("OPEN", 10, unlimited=True)
    invite("JUSTGONE", -24)
    invite("LONGGONE", -24 * 30)
    session.commit()

    body = _needs_you(admin_client)

    assert 'data-needs-you="ending-invites"' in body
    assert 'data-needs-you="expired-invites"' in body
    assert "ENDSOON" in body and "JUSTGONE" in body
    for code in ("LATER", "USEDUP", "OPEN", "LONGGONE"):
        assert code not in body


def test_needs_you_shows_an_available_update(
    admin_client, session, no_health, monkeypatch
):
    monkeypatch.setattr(
        "app.services.needs_you.check_update_available", lambda version: True
    )

    assert 'data-needs-you="update"' in _needs_you(admin_client)


def test_needs_you_needs_a_signed_in_admin(client, session):
    response = client.get("/needs-you-card")

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_home_loads_the_needs_you_card(admin_client):
    body = admin_client.get("/home", headers=HX).get_data(as_text=True)

    assert 'hx-get="/needs-you-card"' in body


def test_needs_you_keeps_the_duplicate_admins_and_the_proxy_notice(
    app, admin_client, session, no_health
):
    from app.models import AdminAccount

    session.add(AdminAccount(username="TESTADMIN"))
    # Without a media server, the card also offers to finish the setup.
    session.add(MediaServer(name="J", server_type="jellyfin", url="http://j.lan"))
    session.commit()

    body = admin_client.get(
        "/needs-you-card", headers={"X-Forwarded-For": "203.0.113.9"}
    ).get_data(as_text=True)

    assert 'data-needs-you="duplicate-admins"' in body
    assert 'data-needs-you="proxy"' in body
    # The shell has these IDs; the card must not repeat them on Home.
    assert 'id="duplicate-admins-notice"' not in body
    assert 'id="proxy-headers-notice"' not in body
    # The badge counts the shown items in the browser (a closed notice
    # does not count).
    assert 'x-data="itemCount"' in body
    assert body.count("data-count-item") == 2


def test_admin_shell_shows_the_update_notice(admin_client, monkeypatch):
    monkeypatch.setattr(
        "app.blueprints.admin.routes.check_update_available", lambda version: True
    )

    body = admin_client.get("/admin").get_data(as_text=True)

    assert 'id="update-notice"' in body
    assert body.index('id="update-notice"') < body.index('id="content"')


def test_needs_you_cuts_a_long_server_error(admin_client, session, monkeypatch):
    health = {
        1: {"server_name": "Down", "server_type": "plex", "error": "x" * 300},
    }
    monkeypatch.setattr(
        "app.services.media.service.get_cached_server_health", lambda: health
    )

    body = _needs_you(admin_client)

    # 97 characters and "..." (Jinja truncate).
    assert "x" * 97 + "..." in body
    assert "x" * 98 not in body


def test_needs_you_isolates_names_and_dates_for_right_to_left(
    admin_client, session, no_health
):
    server = _server(session)
    _user(session, server, "leaving", days=3)

    body = _needs_you(admin_client)

    assert "<bdi>leaving</bdi> (<bdi>" in body


@pytest.mark.parametrize(
    ("accounts", "expected"),
    [
        ([("navidrome", False)], 0),
        ([("navidrome", False), ("jellyfin", False)], 1),
        ([("navidrome", True)], None),  # Wizarr never changes this account
        ([("kavita", False)], None),
    ],
)
def test_the_account_of_the_reset_button(admin_client, session, accounts, expected):
    identity = Identity(primary_username="amy")
    session.add(identity)
    session.commit()
    rows = [
        _user(
            session,
            _server(session, kind, kind),
            "amy",
            identity_id=identity.id,
            is_admin=is_admin,
        )
        for kind, is_admin in accounts
    ]

    body = admin_client.get(f"/user/{rows[0].id}", headers=HX).get_data(as_text=True)

    shown = re.findall(r"/users/(\d+)/reset-password-modal", body)
    assert shown == ([] if expected is None else [str(rows[expected].id)])

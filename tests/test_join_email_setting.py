"""The "Email on the join form" setting: required, optional or hidden (#728).

The joins go through ``POST /invitation/process`` and the real media clients.
Only the calls to the media servers are fakes. No test uses the network.
"""

import re
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import Connection, Invitation, MediaServer, Settings, User
from app.services.companions import ombi as ombi_module
from app.services.media.client_base import CLIENTS
from app.services.media.service import _auto_link_identities

CODE = "EMAIL728"
PASSWORD = "Guest-Password-1"  # test fixture, not a real credential
HX = {"HX-Request": "true"}

# These servers accept an account without an email.
FREE_TYPES = [
    "jellyfin",
    "emby",
    "audiobookshelf",
    "romm",
    "kavita",
    "navidrome",
    "cwng",
]
# These servers refuse it: the setting has no effect.
STRICT_TYPES = ["komga", "drop"]


# ─── Helpers ─────────────────────────────────────────────────────────────


@pytest.fixture
def remote(monkeypatch):
    """The accounts that the clients made: ``accounts`` and ``policies``."""
    world = SimpleNamespace(accounts=[], policies={})

    def make(server_type, username, email):
        account_id = f"{server_type}-{len(world.accounts) + 1}"
        world.accounts.append((server_type, username, email))
        world.policies[account_id] = {}
        return account_id

    def patch(server_type, name, value):
        monkeypatch.setattr(CLIENTS[server_type], name, value)

    for media_browser in ("jellyfin", "emby"):
        patch(
            media_browser,
            "create_user",
            lambda _c, username, _pw, t=media_browser: make(t, username, None),
        )
        patch(media_browser, "_set_specific_folders", lambda *_a: None)
        patch(
            media_browser,
            "get",
            lambda _c, path: SimpleNamespace(
                json=lambda: {"Policy": dict(world.policies[path.rsplit("/", 1)[1]])}
            ),
        )
        patch(
            media_browser,
            "set_policy",
            lambda _c, user_id, policy: world.policies.update({user_id: policy}),
        )
    for by_email in ("audiobookshelf", "romm", "drop", "cwng"):
        patch(
            by_email,
            "create_user",
            lambda _c, username, _pw, email=None, t=by_email, **_kw: make(
                t, username, email
            ),
        )
    patch("audiobookshelf", "apply_invite_libraries", lambda *_a: None)
    patch(
        "kavita",
        "create_user",
        lambda _c, username, _pw, email, *_a, **_kw: make("kavita", username, email),
    )
    patch(
        "komga",
        "create_user",
        lambda _c, username, _pw, email, **_kw: make("komga", username, email),
    )
    patch("komga", "_set_library_access", lambda *_a: None)
    patch(
        "navidrome",
        "_create_invited_account",
        lambda _c, username, _pw, email, _inv: {
            "id": make("navidrome", username, email)
        },
    )
    return world


def _set(value: str) -> None:
    row = Settings.query.filter_by(key="join_email").first()
    if row is None:
        row = Settings(key="join_email")
        db.session.add(row)
    row.value = value
    db.session.commit()


def _invite(*server_types: str, code: str = CODE, **fields) -> Invitation:
    fields = {"unlimited": True, "used": False, **fields}
    invitation = Invitation(code=code, **fields)
    for number, server_type in enumerate(server_types, 1):
        invitation.servers.append(
            MediaServer(
                name=f"{server_type} {number}",
                server_type=server_type,
                url=f"http://{server_type}-{number}.local",
                api_key="k",
            )
        )
    db.session.add(invitation)
    db.session.commit()
    return invitation


def _sign_up(client, username: str, email: str | None = None, **changes):
    data = {
        "code": CODE,
        "username": username,
        "password": PASSWORD,
        "confirm_password": PASSWORD,
        **changes,
    }
    if email is not None:
        data["email"] = email
    return client.post("/invitation/process", data=data)


def _email_input(client, code: str = CODE) -> str | None:
    """The email input of the join form, or None when the page has none."""
    page = client.get(f"/j/{code}").get_data(as_text=True)
    assert 'id="join-form"' in page
    match = re.search(r'<input type="email".*?>', page, re.DOTALL)
    return match.group(0) if match else None


def _is_required(email_input: str | None) -> bool:
    return email_input is not None and "required" in email_input


def _emails() -> dict[str, str | None]:
    db.session.expire_all()
    return {user.username: user.email for user in User.query.all()}


# ─── The setting page ────────────────────────────────────────────────────


def test_general_settings_offer_the_three_values(admin_client, session):
    page = admin_client.get("/settings/general", headers=HX).get_data(as_text=True)
    select = re.search(r'<select id="field-join_email".*?</select>', page, re.DOTALL)

    assert select, "the setting is not on Settings > General"
    options = re.findall(
        r'<option value="(\w+)"\s*(selected)?>\s*(\w+)\s*</option>', select.group(0)
    )
    assert options == [
        ("required", "selected", "Required"),
        ("optional", "", "Optional"),
        ("hidden", "", "Hidden"),
    ]
    assert "Email on the join form" in page
    assert "Guests of Komga and Drop always need an email." in page
    assert "cannot match the accounts of one person" in page


@pytest.mark.parametrize("value", ["required", "optional", "hidden"])
def test_the_admin_saves_the_setting(admin_client, session, value):
    form = {"server_name": "Home", "expiry_action": "delete", "join_email": value}
    page = admin_client.post("/settings/general", data=form, headers=HX).get_data(
        as_text=True
    )

    assert Settings.query.filter_by(key="join_email").one().value == value
    assert re.search(rf'<option value="{value}"\s*selected>', page)

    admin_client.post("/settings/general", data=form | {"join_email": "maybe"})
    assert Settings.query.filter_by(key="join_email").one().value == value


# ─── Each server type and each value ─────────────────────────────────────


@pytest.mark.parametrize("server_type", FREE_TYPES)
def test_the_setting_decides_about_the_email(client, session, remote, server_type):
    _invite(server_type)

    # Nothing is stored: the email is required, as before the setting.
    assert _is_required(_email_input(client))
    for value in ("required", "not-a-value"):
        _set(value)
        assert _is_required(_email_input(client))
        assert _sign_up(client, "nobody").status_code == 200
    assert remote.accounts == []

    _set("optional")
    email_input = _email_input(client)
    assert email_input is not None
    assert not _is_required(email_input)
    assert "Email (optional)" in client.get(f"/j/{CODE}").get_data(as_text=True)
    assert _sign_up(client, "wrong", "not-an-address").status_code == 200
    assert remote.accounts == []
    assert _sign_up(client, "blank", "  ").status_code == 302
    assert _sign_up(client, "gives", "gives@example.com").status_code == 302

    _set("hidden")
    assert _email_input(client) is None
    assert _sign_up(client, "absent").status_code == 302
    # The browser did not show the field, so the server ignores it.
    assert _sign_up(client, "sneaky", "sneaky@example.com").status_code == 302
    assert _sign_up(client, "broken", "not-an-address").status_code == 302

    assert _emails() == {
        "blank": None,
        "gives": "gives@example.com",
        "absent": None,
        "sneaky": None,
        "broken": None,
    }
    sent = {username: email for _type, username, email in remote.accounts}
    assert not any(sent[name] for name in ("blank", "absent", "sneaky", "broken"))


@pytest.mark.parametrize("server_type", STRICT_TYPES)
@pytest.mark.parametrize("value", ["optional", "hidden"])
@pytest.mark.parametrize("others", [(), ("jellyfin",)], ids=["alone", "mixed"])
def test_komga_and_drop_always_need_the_email(
    client, session, remote, server_type, value, others
):
    _set(value)
    _invite("jellyfin", code="JELLY728")
    _invite(*others, server_type)

    assert not _is_required(_email_input(client, "JELLY728"))
    assert _is_required(_email_input(client))
    assert _sign_up(client, "guest").status_code == 200
    assert _sign_up(client, "guest", "not-an-address").status_code == 200
    assert remote.accounts == []

    assert _sign_up(client, "guest", "guest@example.com").status_code == 302
    assert (server_type, "guest", "guest@example.com") in remote.accounts
    assert set(_emails().values()) == {"guest@example.com"}


def test_a_retry_after_the_komga_account_still_asks_for_the_email(
    client, session, remote, monkeypatch
):
    """The page and the submit follow all servers of the invitation."""
    _set("hidden")
    _invite("jellyfin", code="JELLY728")
    assert _email_input(client, "JELLY728") is None
    _invite("komga", "jellyfin", unlimited=False)
    works = CLIENTS["jellyfin"].create_user

    def offline(*_args):
        raise ConnectionError("offline")

    monkeypatch.setattr(CLIENTS["jellyfin"], "create_user", offline)
    assert _sign_up(client, "guest", "guest@example.com").status_code == 302
    monkeypatch.setattr(CLIENTS["jellyfin"], "create_user", works)

    assert _is_required(_email_input(client))
    assert _sign_up(client, "guest").status_code == 200
    assert _sign_up(client, "guest", "guest@example.com").status_code == 302
    assert [user.email for user in User.query.all()] == ["guest@example.com"] * 2


def test_the_join_route_of_a_server_type_follows_the_setting(client, session, remote):
    """POST /jf/join is an older route that makes the same accounts."""
    data = {"code": CODE, "password": PASSWORD, "confirm_password": PASSWORD}
    _invite("jellyfin")
    assert client.post("/jf/join", data=data | {"username": "early"}).status_code == 200

    _set("hidden")
    form = data | {"username": "guest", "email": "guest@example.com"}
    assert client.post("/jf/join", data=form).status_code == 302
    assert _emails() == {"guest": None}

    _invite("jellyfin", "komga", code="BOTH0728")
    form = data | {"username": "both", "code": " BOTH0728 "}
    page = client.post("/jf/join", data=form).get_data(as_text=True)
    assert 'type="email"' in page
    assert _emails() == {"guest": None}


# ─── More guests without an email ────────────────────────────────────────


@pytest.mark.parametrize("server_type", FREE_TYPES)
def test_two_guests_without_an_email_join_one_server(
    client, session, remote, server_type
):
    _set("hidden")
    invitation = _invite(server_type)
    # A row of an older user sync has an empty string, not NULL.
    db.session.add(
        User(username="old", code="", token="old", server_id=invitation.servers[0].id)
    )
    db.session.flush()
    db.session.execute(db.text("UPDATE user SET email = ''"))
    db.session.commit()

    assert _sign_up(client, "first").status_code == 302
    assert _sign_up(client, "second").status_code == 302
    assert _sign_up(client, "second").status_code == 200

    assert [username for _t, username, _e in remote.accounts] == ["first", "second"]
    assert _emails() == {"old": "", "first": None, "second": None}


def test_a_used_email_is_still_refused(client, session, remote):
    _set("optional")
    _invite("jellyfin")
    assert _sign_up(client, "none").status_code == 302
    assert _sign_up(client, "first", "same@example.com").status_code == 302

    second = _sign_up(client, "second", "same@example.com")

    assert "User or e-mail already exists." in second.get_data(as_text=True)
    assert list(_emails()) == ["none", "first"]


def test_emby_sets_the_policy_on_the_new_account(client, session, remote):
    _set("hidden")
    first = _invite("emby", code="FIRST728")
    second = Invitation(code=CODE, unlimited=True, used=False, allow_downloads=True)
    second.servers = list(first.servers)
    db.session.add(second)
    db.session.commit()

    assert _sign_up(client, "first", code="FIRST728").status_code == 302
    assert _sign_up(client, "second").status_code == 302

    downloads = {
        user.username: remote.policies[user.token]["EnableContentDownloading"]
        for user in User.query.all()
    }
    assert downloads == {"first": False, "second": True}


# ─── The accounts of one person ──────────────────────────────────────────


@pytest.mark.parametrize("unlimited", [True, False], ids=["unlimited", "limited"])
def test_the_accounts_of_one_join_are_linked(client, session, remote, unlimited):
    _set("hidden")
    _invite("jellyfin", "emby", "navidrome", unlimited=unlimited)

    assert _sign_up(client, "guest").status_code == 302

    identities = {user.identity_id for user in User.query.all()}
    assert User.query.count() == 3
    assert len(identities) == 1
    assert None not in identities


def test_two_people_without_an_email_are_never_linked(client, session, remote):
    _set("hidden")
    _invite("jellyfin", "audiobookshelf")
    _sign_up(client, "first")
    _sign_up(client, "second")

    _auto_link_identities()

    db.session.expire_all()
    people = {
        name: {u.identity_id for u in User.query.filter_by(username=name)}
        for name in ("first", "second")
    }
    assert len(people["first"]) == len(people["second"]) == 1
    assert None not in people["first"] | people["second"]
    assert people["first"].isdisjoint(people["second"])


def test_the_join_route_of_a_server_type_links_the_accounts(client, session, remote):
    _set("hidden")
    _invite("jellyfin", "emby")
    form = {"code": CODE, "password": PASSWORD, "confirm_password": PASSWORD}

    client.post("/jf/join", data=form | {"username": "first"})
    client.post("/jf/join", data=form | {"username": "second"})

    ids = [u.identity_id for u in User.query.order_by(User.username, User.id)]
    assert ids[0] == ids[1] != ids[2] == ids[3]
    assert None not in ids


# ─── The admin side, the connections and the API ─────────────────────────


def test_people_shows_guests_without_an_email(admin_client, session, remote):
    _set("hidden")
    invitation = _invite("jellyfin")
    _sign_up(admin_client, "first")
    _sign_up(admin_client, "second")
    plex = MediaServer(name="P", server_type="plex", url="http://p.local", api_key="k")
    db.session.add(plex)
    db.session.flush()
    db.session.add(User(username="kid", code="", token="t", server_id=plex.id))
    db.session.commit()

    def table(query=""):
        url = f"/users/table?q={query}"
        page = admin_client.get(url, headers=HX).get_data(as_text=True)
        names = re.findall(r"data-person-name>(\w+)</a>", page)
        return names, page.count("No email"), page.count("Home User")

    # One card for each person. Only Plex has Home users.
    assert table() == (["first", "kid", "second"], 2, 1)
    assert table("second") == (["second"], 1, 0)

    guest = User.query.filter_by(username="first").one()
    page = admin_client.get(f"/user/{guest.id}", headers=HX).get_data(as_text=True)
    assert 'id="user_email"' in page
    assert "None" not in re.search(r'id="user_email".*?>', page, re.DOTALL).group(0)
    dialog = admin_client.get(f"/users/{guest.id}/delete-modal", headers=HX)
    assert "No email" in dialog.get_data(as_text=True)
    assert invitation.used


def test_an_ombi_connection_accepts_a_guest_without_an_email(
    client, session, remote, monkeypatch
):
    _set("hidden")
    invitation = _invite("jellyfin")
    db.session.add(
        Connection(
            name="Ombi",
            connection_type="ombi",
            url="http://ombi.local",
            api_key="k",
            media_server_id=invitation.servers[0].id,
        )
    )
    db.session.commit()
    bodies = []

    def post(_url, json, **_kwargs):
        bodies.append(json)
        return SimpleNamespace(status_code=200, text="")

    monkeypatch.setattr(ombi_module.requests, "post", post)

    assert _sign_up(client, "guest").status_code == 302

    assert [(body["userName"], body["email"]) for body in bodies] == [("guest", "")]
    Connection.query.delete()
    db.session.commit()


def test_the_api_works_for_a_guest_without_an_email(
    client, session, admin_user, remote
):
    from tests.test_api_restx import RAW_KEY, _add_api_key

    _add_api_key(session, admin_user, RAW_KEY)
    headers = {"X-API-Key": RAW_KEY}
    _set("hidden")
    server = MediaServer(
        name="J", server_type="jellyfin", url="http://j.local", api_key="k"
    )
    server.verified = True
    db.session.add(server)
    db.session.commit()

    created = client.post(
        "/api/invitations", json={"server_ids": [server.id]}, headers=headers
    )
    assert created.status_code == 201
    code = created.get_json()["invitation"]["code"]
    assert _sign_up(client, "guest", code=code).status_code == 302

    users = client.get("/api/users", headers=headers).get_json()["users"]
    assert [(user["username"], user["email"]) for user in users] == [("guest", None)]


# ─── What the media servers get and give back ────────────────────────────


def test_a_sync_keeps_no_email_as_null(session):
    """Some servers give an empty string for an account without an email."""
    _invite("audiobookshelf", "romm", "navidrome", "drop", "cwng")
    for server in MediaServer.query.all():
        client = CLIENTS[server.server_type](media_server=server)
        user = client._new_user_row({"id": "1", "username": "guest", "email": ""})
        user.token, user.server_id = "1", server.id
        client._apply_remote_user(
            user, {"id": "1", "username": "guest", "email": ""}, {}
        )
        db.session.add(user)
    db.session.commit()

    assert [user.email for user in User.query.all()] == [None] * 5


def test_the_address_that_kavita_needs_is_not_an_email_of_the_guest(session):
    """Kavita gets ``<name>@wizarr.local`` for a guest who gave no email.

    Two Kavita servers can each have a guest with one name. Their accounts
    must not look like accounts of one person.
    """
    _invite("kavita", "kavita")
    for server in MediaServer.query.all():
        client = CLIENTS["kavita"](media_server=server)
        user = client._new_user_row({"username": "sam", "email": "sam@wizarr.local"})
        user.token, user.server_id = "1", server.id
        db.session.add(user)
    db.session.commit()

    _auto_link_identities()

    assert [(u.email, u.identity_id) for u in User.query.all()] == [(None, None)] * 2


def test_romm_gets_an_empty_text_and_not_null(session, monkeypatch, client):
    """RomM needs the field as text: it answers 422 for null."""
    _set("hidden")
    _invite("romm")
    sent = []

    def post(_client, _path, params=None, **_kwargs):
        sent.append(params)
        return SimpleNamespace(
            status_code=201, json=lambda: {"id": 7}, raise_for_status=lambda: None
        )

    monkeypatch.setattr(CLIENTS["romm"], "post", post)

    assert _sign_up(client, "guest").status_code == 302

    assert [params["email"] for params in sent] == [""]
    assert _emails() == {"guest": None}

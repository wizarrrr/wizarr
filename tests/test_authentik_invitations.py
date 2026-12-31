"""Guests make an Authentik account before the accounts on the servers."""

import datetime
import re

import pytest
import requests

from app.models import (
    AuthentikConfiguration,
    AuthentikEnrollment,
    Invitation,
    MediaServer,
)
from app.services.invites import create_invite
from app.services.ldap.encryption import decrypt_credential, encrypt_credential

BASE = "https://auth.example.com"
JOIN = {"username": "maria", "password": "Secret-123", "confirm_password": "Secret-123"}


class FakeAuthentik:
    """The two endpoints that Wizarr uses, with the rules of Authentik."""

    def __init__(self):
        self.invitations = {}
        self.down = False
        self.designation = "enrollment"
        self.calls = []

    def request(self, method, url, *, json=None, headers, timeout, allow_redirects):
        assert not allow_redirects and timeout
        self.calls.append((method, url))
        if self.down:
            raise requests.ConnectionError("down")
        path = url.removeprefix(f"{BASE}/api/v3/").split("?")[0]
        if headers["Authorization"] != "Bearer good":
            return self._answer(403, {})
        if path == "flows/instances/guests/":
            return self._answer(200, {"pk": "flow-1", "designation": self.designation})
        if path == "stages/invitation/invitations/":
            if method == "GET":
                return self._answer(200, {"results": []})
            pk = f"token-{len(self.calls)}"
            self.invitations[pk] = json
            return self._answer(201, {"pk": pk})
        pk = path.removeprefix("stages/invitation/invitations/").rstrip("/")
        return self._answer(200 if pk in self.invitations else 404, {"pk": pk})

    @staticmethod
    def _answer(status, data):
        response = requests.Response()
        response.status_code = status
        response.json = lambda: data
        return response


@pytest.fixture
def authentik(session, monkeypatch):
    fake = FakeAuthentik()
    monkeypatch.setattr(requests, "request", fake.request)
    session.add(
        AuthentikConfiguration(
            enabled=True,
            base_url=BASE,
            enrollment_flow="guests",
            api_token_encrypted=encrypt_credential("good"),
        )
    )
    session.add(
        MediaServer(name="Films", server_type="jellyfin", url="http://j", api_key="k")
    )
    session.commit()
    yield fake
    session.rollback()
    AuthentikEnrollment.query.delete()
    AuthentikConfiguration.query.delete()
    session.commit()


@pytest.fixture
def joined(monkeypatch):
    """The names that reach the media server."""
    names = []

    class Client:
        def join(self, **data):
            names.append(data["username"])
            return True, "ok"

    monkeypatch.setattr(
        "app.services.invitation_flow.workflows.get_client_for_media_server",
        lambda _server: Client(),
    )
    return names


def invite(**extra):
    server = MediaServer.query.first()
    form = {"server_ids": [str(server.id)], "create_authentik_user": "true"}
    return create_invite({**form, "expires": "week", **extra})


def start(client, code):
    return client.post(f"/j/{code}/authentik")


def token_of(response):
    assert response.status_code == 302
    return re.fullmatch(
        rf"{BASE}/if/flow/guests/\?itoken=(.+)", response.headers["Location"]
    ).group(1)


def test_the_guest_goes_to_authentik_and_comes_back(client, authentik, joined):
    code = invite().code
    page = client.get(f"/j/{code}").text
    assert f"/j/{code}/authentik" in page
    assert "join-form" not in page
    assert not authentik.invitations  # an opened page makes nothing

    token = token_of(start(client, code))
    made = authentik.invitations[token]
    assert made["single_use"] is True
    assert made["flow"] == "flow-1"
    assert code.lower() not in made["name"]
    expires = datetime.datetime.fromisoformat(made["expires"])
    assert expires.replace(tzinfo=None) == Invitation.query.first().expires

    # Coming back proves nothing while the Authentik invitation is unused.
    back = client.get("/join/authentik")
    assert back.headers["Location"] == f"/j/{code}"
    assert "join-form" not in client.get(f"/j/{code}").text

    del authentik.invitations[token]
    assert "join-form" in client.get(f"/j/{code}").text
    # Wizarr remembers it, and does not ask again.
    authentik.down = True
    assert "join-form" in client.get(f"/j/{code}").text


def test_the_guest_comes_back_to_the_invitation_that_they_continued(client, authentik):
    first, second = invite().code, invite().code
    client.get(f"/j/{second}")
    client.get(f"/j/{first}")  # as a late request of an older page does
    start(client, second)
    back = client.get("/join/authentik")
    assert back.headers["Location"].endswith(f"/j/{second}")


def test_a_direct_form_does_not_skip_authentik(client, authentik, joined):
    code = invite().code
    response = client.post("/invitation/process", data={"code": code, **JOIN})
    assert f"/j/{code}/authentik" in response.text
    assert joined == []


def test_one_person_gets_one_authentik_invitation(app, authentik):
    code = invite().code
    first = token_of(start(app.test_client(), code))
    assert token_of(start(app.test_client(), code)) == first
    assert len(authentik.invitations) == 1

    del authentik.invitations[first]
    again = start(app.test_client(), code)
    assert again.headers["Location"] == f"/j/{code}"
    assert authentik.invitations == {}


def test_a_number_of_people_is_the_limit(app, authentik):
    code = invite(max_people="2").code
    browsers = [app.test_client() for _ in range(3)]
    for browser in browsers:
        browser.get(f"/j/{code}")
    first, second = (token_of(start(browser, code)) for browser in browsers[:2])
    assert first != second
    assert start(browsers[2], code).status_code == 200
    assert len(authentik.invitations) == 2

    # The account of one guest does not open the door for another.
    del authentik.invitations[first]
    assert "join-form" in browsers[0].get(f"/j/{code}").text
    assert "join-form" not in browsers[1].get(f"/j/{code}").text


def test_an_expired_authentik_invitation_is_not_a_use(client, session, authentik):
    code = invite(expires="never").code
    first = token_of(start(client, code))
    row = AuthentikEnrollment.query.one()
    row.expires = datetime.datetime(2020, 1, 1)  # noqa: DTZ001
    session.commit()
    del authentik.invitations[first]  # Authentik deletes it too

    assert "join-form" not in client.get(f"/j/{code}").text
    assert token_of(start(client, code)) != first


def test_authentik_is_down(client, authentik, joined):
    code = invite().code
    authentik.down = True
    page = start(client, code)
    assert page.status_code == 200
    assert "Try again later" in page.text
    assert BASE not in page.text

    authentik.down = False  # and the guest can try again at once
    token_of(start(client, code))
    authentik.down = True
    assert "join-form" not in client.get(f"/j/{code}").text


def test_a_request_in_progress_does_not_make_a_second_one(client, session, authentik):
    invitation = invite()
    now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    session.add(AuthentikEnrollment(invite_id=invitation.id, browser="", started=now))
    session.commit()
    assert "being used right now" in start(client, invitation.code).text
    assert authentik.invitations == {}


@pytest.mark.parametrize("change", ["unlimited", "off", "down", "token", "flow"])
def test_the_admin_sees_the_problem_first(session, authentik, change):
    config = AuthentikConfiguration.query.one()
    extra = {}
    if change == "unlimited":
        extra["unlimited"] = "true"
    elif change == "off":
        config.enabled = False
    elif change == "down":
        authentik.down = True
    elif change == "token":
        config.api_token_encrypted = encrypt_credential("bad")
    else:
        authentik.designation = "authentication"
    session.commit()
    with pytest.raises(ValueError, match="Authentik"):
        invite(**extra)
    assert Invitation.query.count() == 0


def test_an_invitation_without_the_switch_is_unchanged(client, authentik):
    code = invite(create_authentik_user="").code
    assert "join-form" in client.get(f"/j/{code}").text
    assert start(client, code).headers["Location"] == f"/j/{code}"
    assert authentik.calls == []


def test_a_wrong_code_makes_nothing(client, authentik):
    assert start(client, "WRONGCODE1").status_code == 404
    assert authentik.calls == []


def test_a_deleted_invitation_takes_its_rows_along(client, session, authentik):
    invitation = invite()
    start(client, invitation.code)
    session.delete(session.get(Invitation, invitation.id))
    session.commit()
    assert AuthentikEnrollment.query.count() == 0


def save(client, **data):
    form = {"enabled": "true", "base_url": BASE, "enrollment_flow": "guests"}
    return client.post("/settings/authentik", data={**form, **data})


def test_settings_keep_the_token_only_for_its_address(admin_client, authentik):
    assert "/join/authentik" in admin_client.get("/settings/authentik").text
    assert "good" not in save(admin_client).text
    config = AuthentikConfiguration.query.one()
    assert decrypt_credential(config.api_token_encrypted) == "good"

    save(admin_client, base_url="https://other.example.com")
    assert AuthentikConfiguration.query.one().api_token_encrypted is None


@pytest.mark.parametrize("address", ["auth.example.com", "file:///etc", "https://x/?a"])
def test_settings_refuse_a_wrong_address(admin_client, authentik, address):
    save(admin_client, base_url=address)
    assert AuthentikConfiguration.query.one().base_url == BASE


def test_connection_test(admin_client, authentik):
    form = {"base_url": BASE, "enrollment_flow": "guests"}
    url = "/settings/authentik/test"
    assert "the flow exists" in admin_client.post(url, data=form).text
    assert "403" in admin_client.post(url, data={**form, "api_token": "bad"}).text


def test_settings_need_an_admin(client, authentik):
    assert client.get("/settings/authentik").status_code in (302, 401)
    assert client.post("/settings/authentik/test").status_code in (302, 401)

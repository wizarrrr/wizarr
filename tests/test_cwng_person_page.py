"""CWNG options on the person card: downloads, password reset, library mode."""

import pytest
from flask import render_template_string

from app.models import Identity, MediaServer, PasswordResetToken, User
from app.services.media import client_base
from app.services.media.cwng import CwngClient, CwngError
from app.services.person_page import PERMISSION_TYPES, RESET_TYPES, context
from tests.cwng_fake import TOKEN, URL, FakeCwng

HX = {"HX-Request": "true"}


@pytest.fixture
def cwng(monkeypatch):
    fake = FakeCwng()
    monkeypatch.setattr(client_base, "get_http_session", lambda: fake)
    return fake


@pytest.fixture
def server(session):
    row = MediaServer(name="Livros", server_type="cwng", url=URL, api_key=TOKEN)
    session.add(row)
    session.commit()
    return row


def _reader(cwng, session, server, name="sam", **fields):
    user_id = cwng.add_user(
        name,
        password="Password-1",
        email=f"{name}@example.com",
        roles={"viewer": True, "download": True},
        library_mode=fields.pop("library_mode", "monolibrary"),
        auto_add_new_books=fields.pop("auto_add_new_books", False),
    )
    user = User(
        token=str(user_id),
        username=name,
        email=f"{name}@example.com",
        code="None",
        server_id=server.id,
        allow_downloads=True,
        cwng_library_mode=cwng.users[user_id]["library_mode"],
        cwng_auto_add_new_books=cwng.users[user_id]["auto_add_new_books"],
        **fields,
    )
    session.add(user)
    session.commit()
    return user, user_id


def test_permission_and_reset_types_include_cwng():
    assert "cwng" in PERMISSION_TYPES
    assert "cwng" in RESET_TYPES
    assert "jellyfin" in RESET_TYPES


def test_person_page_shows_cwng_download_reset_library_and_logo(
    admin_client, session, server, cwng
):
    user, _user_id = _reader(cwng, session, server, auto_add_new_books=True)

    body = admin_client.get(f"/user/{user.id}", headers=HX).get_data(as_text=True)

    assert f'id="allow_downloads_{user.id}"' in body
    assert f"/users/{user.id}/reset-password-modal" in body
    assert f"/user/{user.id}/cwng-library" in body
    assert 'name="library_mode"' in body
    assert 'value="monolibrary"' in body
    assert 'id="auto_add_new_books_' + str(user.id) + '"' in body
    assert "img/svg-logos/cwng.svg" in body
    assert "Livros" in body


def test_person_page_reads_cwng_options_from_the_database(
    admin_client, session, server, cwng, monkeypatch
):
    user, _user_id = _reader(
        cwng,
        session,
        server,
        library_mode="personal_library",
        auto_add_new_books=True,
    )
    calls: list[str] = []

    def no_client(server, *args, **kwargs):
        calls.append(f"client for {server.name}")
        raise AssertionError("the person page called a media server")

    monkeypatch.setattr(
        "app.services.media.service.get_client_for_media_server", no_client
    )

    body = admin_client.get(f"/user/{user.id}", headers=HX).get_data(as_text=True)

    assert calls == []
    assert 'value="personal_library"' in body
    assert "selected" in body


def test_allow_downloads_toggle_updates_cwng_and_the_database(
    admin_client, session, server, cwng
):
    user, user_id = _reader(cwng, session, server)

    response = admin_client.post(
        f"/user/{user.id}/permissions",
        data={"permission_type": "allow_downloads", "enabled": "false"},
        headers=HX,
    )

    assert response.status_code == 200
    session.refresh(user)
    assert user.allow_downloads is False
    assert cwng.users[user_id]["roles"]["download"] is False
    assert cwng.users[user_id]["roles"]["viewer"] is True
    update_calls = [
        kwargs.get("json")
        for method, path, kwargs in cwng.calls
        if method == "POST" and path == f"/api/v1/admin/users/{user_id}"
    ]
    assert {"roles": {"viewer": True, "download": False}} in update_calls


def test_reset_password_modal_and_post_work_for_cwng(
    admin_client, client, session, server, cwng
):
    user, user_id = _reader(cwng, session, server)

    modal = admin_client.get(f"/users/{user.id}/reset-password-modal")
    assert modal.status_code == 200
    assert b"Generate Reset Link" in modal.data

    generated = admin_client.post(f"/users/{user.id}/generate-reset-link")
    assert generated.status_code == 200
    token = PasswordResetToken.query.filter_by(user_id=user.id, used=False).one()

    form = {"new_password": "New-Password-2", "confirm_password": "New-Password-2"}
    response = client.post(f"/reset/{token.code}", data=form)

    assert response.status_code == 200
    assert b"Password Reset Successful!" in response.data
    assert cwng.passwords[user_id] == "New-Password-2"
    reset_paths = [path for method, path, _kwargs in cwng.calls if method == "POST"]
    assert f"/api/v1/admin/users/{user_id}" in reset_paths
    assert f"/api/v1/admin/users/{user_id}/reset-password" not in reset_paths


def test_person_with_jellyfin_and_cwng_can_reset_either(
    admin_client, session, server, cwng
):
    jellyfin = MediaServer(
        name="Movies",
        server_type="jellyfin",
        url="http://jelly.local",
        api_key="k",
    )
    session.add(jellyfin)
    session.commit()
    identity = Identity(primary_email="pat@example.com")
    session.add(identity)
    session.commit()
    jelly_user = User(
        token="jelly-token",
        username="pat",
        email="pat@example.com",
        code="None",
        server_id=jellyfin.id,
        identity_id=identity.id,
    )
    session.add(jelly_user)
    session.commit()
    cwng_user, _user_id = _reader(cwng, session, server, name="pat")
    cwng_user.identity_id = identity.id
    session.commit()

    body = admin_client.get(f"/user/{jelly_user.id}", headers=HX).get_data(as_text=True)

    assert f"/users/{jelly_user.id}/reset-password-modal" in body
    assert f"/users/{cwng_user.id}/reset-password-modal" in body
    assert "Reset password (Movies)" in body
    assert "Reset password (Livros)" in body

    with admin_client.application.app_context():
        page = context(jelly_user)
    assert [account.id for account in page["reset_accounts"]] == [
        jelly_user.id,
        cwng_user.id,
    ]
    assert page["reset_account"].id == jelly_user.id


def test_sync_stores_library_options(app, session, server, cwng):
    cwng.add_user(
        "reader",
        password="Password-1",
        email="reader@example.com",
        roles={"viewer": True},
        library_mode="personal_library",
        auto_add_new_books=True,
    )
    with app.app_context():
        users = CwngClient(media_server=server).list_users()
    assert users[0].cwng_library_mode == "personal_library"
    assert users[0].cwng_auto_add_new_books is True


def test_sync_leaves_library_options_when_cwng_omits_them(app, session, server, cwng):
    cwng.include_library_fields = False
    user_id = cwng.add_user(
        "reader",
        password="Password-1",
        email="reader@example.com",
        roles={"viewer": True},
    )
    row = User(
        token=str(user_id),
        username="reader",
        email="reader@example.com",
        code="cwng",
        server_id=server.id,
        cwng_library_mode="personal_library",
        cwng_auto_add_new_books=True,
    )
    session.add(row)
    session.commit()

    with app.app_context():
        CwngClient(media_server=server).list_users()

    session.refresh(row)
    assert row.cwng_library_mode == "personal_library"
    assert row.cwng_auto_add_new_books is True


def test_update_library_options_posts_to_cwng(app, session, server, cwng):
    user, user_id = _reader(cwng, session, server)
    with app.app_context():
        body = CwngClient(media_server=server).update_library_options(
            user.token,
            library_mode="personal_library",
            auto_add_new_books=True,
        )
    assert body["library_mode"] == "personal_library"
    assert body["auto_add_new_books"] is True
    assert cwng.users[user_id]["library_mode"] == "personal_library"
    assert cwng.users[user_id]["auto_add_new_books"] is True


def test_update_library_options_rejects_an_unknown_mode(app, server, cwng):
    user_id = cwng.add_user(
        "sam", password="Password-1", email="sam@example.com", roles={"viewer": True}
    )
    with app.app_context(), pytest.raises(CwngError, match="library_mode") as caught:
        CwngClient(media_server=server).update_library_options(
            str(user_id), library_mode="shared"
        )
    assert caught.value.code == "invalid_library_mode"


def test_person_card_library_update_persists(admin_client, session, server, cwng):
    user, user_id = _reader(cwng, session, server)

    response = admin_client.post(
        f"/user/{user.id}/cwng-library",
        data={"library_mode": "personal_library", "auto_add_new_books": "true"},
        headers=HX,
    )

    assert response.status_code == 200
    assert response.headers["HX-Trigger"] == "closeModal"
    session.refresh(user)
    assert user.cwng_library_mode == "personal_library"
    assert user.cwng_auto_add_new_books is True
    assert cwng.users[user_id]["library_mode"] == "personal_library"
    assert cwng.users[user_id]["auto_add_new_books"] is True


def test_person_card_library_update_rejects_invalid_mode(
    admin_client, session, server, cwng
):
    user, user_id = _reader(cwng, session, server)

    response = admin_client.post(
        f"/user/{user.id}/cwng-library",
        data={"library_mode": "shared"},
        headers=HX,
    )

    assert response.status_code == 200
    assert response.headers["HX-Retarget"] == f"#cwng-library-error-{user.id}"
    session.refresh(user)
    assert user.cwng_library_mode == "monolibrary"
    assert cwng.users[user_id]["library_mode"] == "monolibrary"


def test_person_card_library_mode_rejected_does_not_persist(
    admin_client, session, server, cwng
):
    cwng.reject_library_mode = True
    user, user_id = _reader(cwng, session, server)

    response = admin_client.post(
        f"/user/{user.id}/cwng-library",
        data={"library_mode": "personal_library"},
        headers=HX,
    )

    assert response.status_code == 200
    assert response.headers["HX-Retarget"] == f"#cwng-library-error-{user.id}"
    assert b"cannot switch library mode" in response.data
    session.refresh(user)
    assert user.cwng_library_mode == "monolibrary"
    assert cwng.users[user_id]["library_mode"] == "monolibrary"


def test_server_logo_cwng_uses_the_svg(app):
    with app.test_request_context():
        admin = render_template_string(
            '{% from "admin/_macros.html" import server_logo %}{{ server_logo("cwng") }}'
        )
        public = render_template_string(
            '{% from "public/macros.html" import server_logo %}{{ server_logo("cwng") }}'
        )
    assert "img/svg-logos/cwng.svg" in admin
    assert "img/svg-logos/cwng.svg" in public
    assert ">C</span>" not in admin

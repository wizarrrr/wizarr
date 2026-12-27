import datetime
import re
from email import message_from_bytes
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import MediaServer, Settings, User
from app.services.email import (
    SMTP_SETTING_DEFAULTS,
    get_smtp_settings,
    save_smtp_settings,
    send_user_lifecycle_email,
)
from app.services.expiry import disable_or_delete_user_if_expired
from app.services.media.client_base import MediaClient
from app.services.media.service import delete_user, remove_user_from_server


class ActivationTestClient(MediaClient):
    def libraries(self):
        return {}

    def create_user(self, *args, **kwargs):
        return {}

    def update_user(self, *args, **kwargs):
        return {}

    def delete_user(self, *args, **kwargs):
        return {}

    def disable_user(self, user_id: str) -> bool:
        return True

    def enable_user(self, user_id: str) -> bool:
        return True

    def get_user(self, *args, **kwargs):
        return {}

    def list_users(self, *args, **kwargs):
        return []

    def _fetch_remote_users(self):
        return {}

    def _new_user_row(self, remote_user):
        return User(token="test", username="test")

    def _apply_remote_user(self, user, remote_user, context):
        return None

    def now_playing(self):
        return []

    def statistics(self):
        return {}

    def scan_libraries(self, url=None, token=None):
        return {}

    def _do_join(self, username, password, confirm, email, code):
        self._create_user_with_identity_linking(
            {
                "token": "token-123",
                "username": username,
                "email": email,
                "code": code,
                "server_id": self.server_id,
                "expires": datetime.datetime.now(datetime.UTC)
                + datetime.timedelta(days=14),
            }
        )
        db.session.commit()
        return True, "ok"


@pytest.fixture
def sent_emails(monkeypatch):
    """Turn the emails on, and collect the messages instead of sending them."""
    messages = []
    monkeypatch.setattr(
        "app.services.email.Mail.send", lambda self, message: messages.append(message)
    )
    monkeypatch.setattr(
        "app.services.email.get_smtp_settings",
        lambda include_password=True: {
            **SMTP_SETTING_DEFAULTS,
            "smtp_enabled": True,
            "smtp_host": "smtp.example.com",
            "smtp_from_address": "noreply@example.com",
        },
    )
    return messages


def _email_user(**server):
    return SimpleNamespace(
        id=1,
        username="maya",
        email="maya@example.com",
        expires=datetime.datetime(2030, 1, 15, 12, tzinfo=datetime.UTC),
        server=SimpleNamespace(
            **{
                "name": "Northside",
                "server_type": "jellyfin",
                "url": "http://10.0.0.5:8096",
                "external_url": "https://jellyfin.example.com",
                **server,
            }
        ),
    )


def test_send_user_lifecycle_email_renders_message(app, session, monkeypatch):
    captured = {}

    def fake_send(self, message):
        captured["subject"] = message.subject
        captured["html"] = message.html
        captured["body"] = message.body

    monkeypatch.setattr("app.services.email.Mail.send", fake_send)
    monkeypatch.setattr(
        "app.services.email.get_smtp_settings",
        lambda include_password=True: {
            "smtp_enabled": True,
            "smtp_host": "smtp.example.com",
            "smtp_port": 587,
            "smtp_username": "mailer",
            "smtp_password": "secret",
            "smtp_from_address": "noreply@example.com",
            "smtp_from_name": "Wizarr",
            "smtp_use_tls": True,
            "smtp_use_ssl": False,
            "smtp_language": "en",
        },
    )

    with app.app_context():
        server = MediaServer(
            name="Test Server",
            server_type="jellyfin",
            url="http://localhost:8096",
            api_key="test-key",
        )
        session.add(server)
        session.flush()
        user = User(
            token="user-token",
            username="mailer_user",
            email="mailer@example.com",
            code="MAIL123",
            expires=datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=7),
            server_id=server.id,
        )
        session.add(user)
        session.commit()

        assert send_user_lifecycle_email(
            user,
            event_type="activated",
            server_name=server.name,
            expires_at=user.expires,
        )

    assert "Test Server" in captured["subject"]
    assert "mailer@example.com" in captured["html"]
    assert "Expiry Date" in captured["body"]


def test_lifecycle_email_does_not_need_a_request(app, sent_emails):
    """The expiry job of the scheduler sends its emails outside of a request."""
    results = []

    def job():
        with app.app_context():
            results.append(
                send_user_lifecycle_email(
                    _email_user(), event_type="expired", action_label="disabled"
                )
            )

    # A new thread, because pytest-flask pushes a request context in this one.
    thread = Thread(target=job)
    thread.start()
    thread.join()

    assert results == [True]
    assert "your account has been disabled" in sent_emails[0].body


@pytest.mark.parametrize("event_type", ["activated", "expired", "deleted"])
@pytest.mark.parametrize("server_type", ["jellyfin", "kavita"])
def test_lifecycle_email_carries_its_images(app, sent_emails, event_type, server_type):
    """Mail clients block remote images, and Wizarr can have no public address."""
    user = _email_user(server_type=server_type)
    assert send_user_lifecycle_email(user, event_type=event_type)

    message = message_from_bytes(sent_emails[0].as_bytes())
    images = {
        part["Content-ID"].strip("<>"): part.get_payload(decode=True)
        for part in message.walk()
        if part.get_content_type() == "image/png"
    }
    sources = re.findall(r'<img[^>]* src="([^"]*)"', sent_emails[0].html)

    assert message.get_content_type() == "multipart/related"
    assert len(images) == 3
    assert {f"cid:{content_id}" for content_id in images} == set(sources)
    assert all(data.startswith(b"\x89PNG") for data in images.values())


def test_activation_email_links_to_the_public_address(app, sent_emails):
    user = _email_user()
    assert send_user_lifecycle_email(user, event_type="activated")
    assert send_user_lifecycle_email(user, event_type="expired")
    assert send_user_lifecycle_email(
        _email_user(external_url=None), event_type="activated"
    )
    activated, expired, internal_only = sent_emails

    assert 'href="https://jellyfin.example.com"' in activated.html
    assert "Open Jellyfin: https://jellyfin.example.com" in activated.body
    for message in (expired, internal_only):
        assert "Open Jellyfin" not in message.html + message.body
    for message in sent_emails:
        assert "10.0.0.5" not in message.html + message.body


def test_email_colors_are_design_tokens(app, sent_emails):
    """Mail clients have no CSS variables, so the emails copy the token values."""
    assert send_user_lifecycle_email(_email_user(), event_type="activated")
    style = Path(app.root_path, "static/src/style.css").read_text(encoding="utf-8")
    tokens = set(re.findall(r"--c-[\w-]+: (#[0-9a-f]{6});", style))
    colors = set(re.findall(r"#[0-9a-fA-F]{6}\b", sent_emails[0].html))

    assert len(colors) > 10
    assert colors <= tokens


def test_media_client_join_triggers_activation_email(app, session, monkeypatch):
    email_calls = []

    monkeypatch.setattr(
        "app.services.media.client_base.send_user_lifecycle_email",
        lambda user, **kwargs: email_calls.append((user.username, kwargs)) or True,
    )
    monkeypatch.setattr(
        "app.services.media.client_base.notify",
        lambda *args, **kwargs: None,
    )

    with app.app_context():
        server = MediaServer(
            name="Activation Server",
            server_type="jellyfin",
            url="http://localhost:8096",
            api_key="test-key",
        )
        session.add(server)
        session.commit()

        client = ActivationTestClient(media_server=server)
        success, _ = client.join(
            username="new_user",
            password="Password123",
            confirm="Password123",
            email="new@example.com",
            code="JOIN123",
        )

    assert success is True
    assert len(email_calls) == 1
    assert email_calls[0][0] == "new_user"
    assert email_calls[0][1]["event_type"] == "activated"
    assert email_calls[0][1]["server_name"] == "Activation Server"
    assert email_calls[0][1]["expires_at"] is not None


def test_expiry_cleanup_sends_expired_email_when_disabling(app, session, monkeypatch):
    email_calls = []

    monkeypatch.setattr(
        "app.services.expiry.disable_user",
        lambda _user_id, *args, **kwargs: True,
    )
    monkeypatch.setattr(
        "app.services.expiry.send_user_lifecycle_email",
        lambda user, **kwargs: email_calls.append((user.username, kwargs)) or True,
    )
    monkeypatch.setattr("app.services.expiry.time.sleep", lambda _seconds: None)

    with app.app_context():
        session.add(Settings(key="expiry_action", value="disable"))
        server = MediaServer(
            name="Expiry Server",
            server_type="jellyfin",
            url="http://localhost:8096",
            api_key="test-key",
        )
        session.add(server)
        session.flush()
        user = User(
            token="expired-token",
            username="expiring_user",
            email="expired@example.com",
            code="EXP123",
            expires=(
                datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
            ).replace(tzinfo=None),
            server_id=server.id,
        )
        session.add(user)
        session.commit()

        processed = disable_or_delete_user_if_expired()
        user_id = user.id

    assert processed == [user_id]
    assert len(email_calls) == 1
    assert email_calls[0][0] == "expiring_user"
    assert email_calls[0][1]["event_type"] == "expired"
    assert email_calls[0][1]["server_name"] == "Expiry Server"
    assert email_calls[0][1]["action_label"] == "disabled"


def test_mailing_settings_route_renders_for_logged_in_admin(admin_client):
    response = admin_client.get("/settings/mailing", headers={"HX-Request": "true"})
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "User Lifecycle Emails" in html
    assert "Enable User Lifecycle Emails" in html
    assert 'role="switch"' in html
    assert "data-password-toggle" in html
    # All configured Wizarr languages should be selectable, not just en/de.
    assert '<option value="fr"' in html
    assert '<option value="zh_Hans"' in html
    assert '<option value="he"' in html


def test_direct_load_of_mailing_opens_the_settings_page(admin_client):
    body = admin_client.get("/settings/mailing").get_data(as_text=True)

    assert "<html" in body
    assert "x-data=\"tabs('mailing')\"" in body


def test_smtp_language_accepts_all_configured_locales(app, session):
    with app.app_context():
        save_smtp_settings({"smtp_language": "fr"})
        assert get_smtp_settings(include_password=False)["smtp_language"] == "fr"

        save_smtp_settings({"smtp_language": "pt-BR"})
        assert get_smtp_settings(include_password=False)["smtp_language"] == "pt_BR"

        # Unknown locales fall back to the default language.
        setting = Settings.query.filter_by(key="smtp_language").first()
        setting.value = "xx_INVALID"
        session.commit()
        assert get_smtp_settings(include_password=False)["smtp_language"] == "en"


@pytest.mark.parametrize(
    ("locale", "expected_lang", "expected_dir"),
    [
        ("he", "he", "rtl"),
        ("fa", "fa", "rtl"),
        ("zh_Hans", "zh-Hans", "ltr"),
    ],
)
def test_lifecycle_email_sets_html_lang_and_dir_from_locale(
    app, monkeypatch, locale, expected_lang, expected_dir
):
    messages = []
    monkeypatch.setattr(
        "app.services.email.Mail.send", lambda self, message: messages.append(message)
    )
    monkeypatch.setattr(
        "app.services.email.get_smtp_settings",
        lambda include_password=True: {
            **SMTP_SETTING_DEFAULTS,
            "smtp_enabled": True,
            "smtp_host": "smtp.example.com",
            "smtp_from_address": "noreply@example.com",
            "smtp_language": locale,
        },
    )

    with app.app_context():
        assert send_user_lifecycle_email(_email_user(), event_type="activated")

    assert f'<html lang="{expected_lang}" dir="{expected_dir}">' in messages[0].html


def test_save_smtp_settings_blank_password_keeps_existing_secret(
    app, session, monkeypatch
):
    save_calls = []

    monkeypatch.setattr(
        "app.services.email.load_secrets",
        lambda: {"smtp_password": "already-set"},
    )
    monkeypatch.setattr(
        "app.services.email.save_secrets",
        lambda secrets: save_calls.append(secrets.copy()),
    )

    with app.app_context():
        save_smtp_settings(
            {
                "smtp_enabled": True,
                "smtp_host": "smtp.example.com",
                "smtp_port": 587,
                "smtp_username": "mailer",
                "smtp_password": "",
                "smtp_from_address": "noreply@example.com",
                "smtp_from_name": "Wizarr",
                "smtp_use_tls": True,
                "smtp_use_ssl": False,
                "smtp_language": "en",
            }
        )
        smtp_host_setting = Settings.query.filter_by(key="smtp_host").first()

    assert save_calls == []
    assert smtp_host_setting is not None
    assert smtp_host_setting.value == "smtp.example.com"


def test_delete_user_handles_ldap_flag_and_still_deletes(app, session, monkeypatch):
    email_calls = []

    class DummyDeleteClient:
        def delete_user(self, _identifier):
            return True

    monkeypatch.setattr(
        "app.services.media.service.send_user_lifecycle_email",
        lambda user, **kwargs: email_calls.append((user.username, kwargs)) or True,
    )
    monkeypatch.setattr(
        "app.services.media.service.get_client_for_media_server",
        lambda _server: DummyDeleteClient(),
    )
    monkeypatch.setattr(
        "app.services.media.service._delete_from_companion_apps",
        lambda _user: None,
    )

    with app.app_context():
        server = MediaServer(
            name="LDAP Compat Server",
            server_type="jellyfin",
            url="http://localhost:8096",
            api_key="test-key",
        )
        session.add(server)
        session.flush()
        user = User(
            token="ldap-compat-token",
            username="ldap_compat_user",
            email="ldap@example.com",
            code="LDAP123",
            server_id=server.id,
        )
        session.add(user)
        session.commit()
        user_id = user.id

        # Simulate upstream LDAP user flag in environments where the model includes it.
        # On this branch, the attribute is not persisted but should still be safely handled.
        user.is_ldap_user = True
        delete_user(user_id)

        assert db.session.get(User, user_id) is None

    assert len(email_calls) == 1
    assert email_calls[0][0] == "ldap_compat_user"
    assert email_calls[0][1]["event_type"] == "deleted"


def test_remove_user_from_server_sends_deleted_email_after_success(
    app, session, monkeypatch
):
    email_calls = []

    class DummyDeleteClient:
        def delete_user(self, _identifier):
            return True

    monkeypatch.setattr(
        "app.services.media.service.send_user_lifecycle_email",
        lambda user, **kwargs: email_calls.append((user.username, kwargs)) or True,
    )
    monkeypatch.setattr(
        "app.services.media.service.get_client_for_media_server",
        lambda _server: DummyDeleteClient(),
    )
    monkeypatch.setattr(
        "app.services.media.service._delete_from_companion_apps",
        lambda _user: None,
    )

    with app.app_context():
        server = MediaServer(
            name="Server Removal Success",
            server_type="jellyfin",
            url="http://localhost:8096",
            api_key="test-key",
        )
        session.add(server)
        session.flush()
        user = User(
            token="server-removal-success-token",
            username="server_removal_success_user",
            email="success@example.com",
            code="REM123",
            server_id=server.id,
        )
        session.add(user)
        session.commit()
        user_id = user.id

        assert remove_user_from_server(user_id, server.id) is True
        assert db.session.get(User, user_id) is None

    assert len(email_calls) == 1
    assert email_calls[0][0] == "server_removal_success_user"
    assert email_calls[0][1]["event_type"] == "deleted"


@pytest.mark.parametrize("remove", [delete_user, remove_user_from_server])
def test_deleted_email_shows_the_server_type(
    app, session, monkeypatch, sent_emails, remove
):
    """The email comes after the delete, so it cannot read the server any more."""
    monkeypatch.setattr(
        "app.services.media.service.get_client_for_media_server",
        lambda _server: SimpleNamespace(delete_user=lambda _identifier: True),
    )
    monkeypatch.setattr(
        "app.services.media.service._delete_from_companion_apps",
        lambda _user: None,
    )

    with app.app_context():
        server = MediaServer(
            name="Northside",
            server_type="audiobookshelf",
            url="http://localhost:13378",
            api_key="test-key",
        )
        session.add(server)
        session.flush()
        user = User(
            token="deleted-type-token",
            username="maya",
            email="maya@example.com",
            code="DEL123",
            server_id=server.id,
        )
        session.add(user)
        session.commit()

        remove(*((user.id,) if remove is delete_user else (user.id, server.id)))

    assert "Audiobookshelf" in sent_emails[0].html
    assert "cid:server-audiobookshelf@wizarr" in sent_emails[0].html


def test_remove_user_from_server_does_not_send_email_on_remote_failure(
    app, session, monkeypatch
):
    email_calls = []

    class DummyDeleteClient:
        def delete_user(self, _identifier):
            msg = "remote failure"
            raise RuntimeError(msg)

    monkeypatch.setattr(
        "app.services.media.service.send_user_lifecycle_email",
        lambda user, **kwargs: email_calls.append((user.username, kwargs)) or True,
    )
    monkeypatch.setattr(
        "app.services.media.service.get_client_for_media_server",
        lambda _server: DummyDeleteClient(),
    )
    monkeypatch.setattr(
        "app.services.media.service._delete_from_companion_apps",
        lambda _user: None,
    )

    with app.app_context():
        server = MediaServer(
            name="Server Removal Failure",
            server_type="jellyfin",
            url="http://localhost:8096",
            api_key="test-key",
        )
        session.add(server)
        session.flush()
        user = User(
            token="server-removal-failure-token",
            username="server_removal_failure_user",
            email="failure@example.com",
            code="REM124",
            server_id=server.id,
        )
        session.add(user)
        session.commit()
        user_id = user.id

        assert remove_user_from_server(user_id, server.id) is True
        assert db.session.get(User, user_id) is None

    assert email_calls == []

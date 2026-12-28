"""How the emails to guests look, and the page with their settings.

tests/test_guest_emails.py checks who gets an email, and when.
"""

import datetime
import re
from pathlib import Path

import pytest
from flask_babel import force_locale

from app.models import Settings
from app.services.email import (
    SMTP_SETTING_DEFAULTS,
    Account,
    _guest_message,
    get_smtp_settings,
    save_smtp_settings,
)
from tests.fake_smtp import html_of, text_of


def _account(**changes):
    values = {
        "user_id": 1,
        "username": "maya",
        "address": "maya@example.com",
        "server_name": "Northside",
        "server_type": "jellyfin",
        "server_url": "https://jellyfin.example.com",
        "expires": datetime.datetime(2030, 1, 15, 12, tzinfo=datetime.UTC),
        "expiry_action": "deleted",
        **changes,
    }
    return Account(**values)


def _email(event, *accounts, locale="en"):
    settings = {**SMTP_SETTING_DEFAULTS, "smtp_from_address": "noreply@example.com"}
    with force_locale(locale):
        return _guest_message(settings, event, [*accounts] or [_account()])


@pytest.mark.parametrize("event", ["activated", "expired", "deleted"])
@pytest.mark.parametrize("server_type", ["jellyfin", "kavita"])
def test_lifecycle_email_carries_its_images(app, event, server_type):
    """Mail clients block remote images, and Wizarr can have no public address."""
    message = _email(event, _account(server_type=server_type))
    images = {
        part["Content-ID"].strip("<>"): part.get_payload(decode=True)
        for part in message.walk()
        if part.get_content_type() == "image/png"
    }
    sources = re.findall(r'<img[^>]* src="([^"]*)"', html_of(message))

    assert message.get_content_type() == "multipart/alternative"
    text, related = message.iter_parts()
    assert text.get_content_type() == "text/plain"
    assert related.get_content_type() == "multipart/related"
    assert len(images) == 3
    assert {f"cid:{content_id}" for content_id in images} == set(sources)
    assert all(data.startswith(b"\x89PNG") for data in images.values())


def test_only_the_activation_email_has_links_to_the_server(app):
    activated, expired, deleted = map(_email, ["activated", "expired", "deleted"])

    assert 'href="https://jellyfin.example.com"' in html_of(activated)
    assert "Open Jellyfin: https://jellyfin.example.com" in text_of(activated)
    for message in (expired, deleted):
        for body in (html_of(message), text_of(message)):
            assert "Open Jellyfin" not in body and "Get the app" not in body


def test_expired_email_for_accounts_with_different_actions(app):
    films, games = _account(), _account(user_id=2, expiry_action="disabled")

    assert "your account has been deleted" in text_of(_email("expired", films))
    assert "your account has been disabled" in text_of(_email("expired", games))
    both = text_of(_email("expired", films, games))
    assert "Your access has reached its end date." in both


def test_email_colors_are_design_tokens(app):
    """Mail clients have no CSS variables, so the emails copy the token values."""
    style = Path(app.root_path, "static/src/style.css").read_text(encoding="utf-8")
    tokens = set(re.findall(r"--c-[\w-]+: (#[0-9a-f]{6});", style))
    colors = set(re.findall(r"#[0-9a-fA-F]{6}\b", html_of(_email("activated"))))

    assert len(colors) > 10
    assert colors <= tokens


@pytest.mark.parametrize(
    ("locale", "expected_lang", "expected_dir"),
    [
        ("he", "he", "rtl"),
        ("fa", "fa", "rtl"),
        ("zh_Hans", "zh-Hans", "ltr"),
    ],
)
def test_lifecycle_email_sets_html_lang_and_dir_from_locale(
    app, locale, expected_lang, expected_dir
):
    html = html_of(_email("activated", locale=locale))

    assert f'<html lang="{expected_lang}" dir="{expected_dir}">' in html


def test_mailing_settings_route_renders_for_logged_in_admin(admin_client):
    response = admin_client.get("/settings/mailing", headers={"HX-Request": "true"})
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "Emails to guests" in html
    assert "Send emails to guests" in html
    assert "ifecycle" not in html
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
        assert get_smtp_settings()["smtp_language"] == "fr"

        save_smtp_settings({"smtp_language": "pt-BR"})
        assert get_smtp_settings()["smtp_language"] == "pt_BR"

        # Unknown locales fall back to the default language.
        setting = Settings.query.filter_by(key="smtp_language").first()
        setting.value = "xx_INVALID"
        session.commit()
        assert get_smtp_settings()["smtp_language"] == "en"

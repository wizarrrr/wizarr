"""The "What's new" dialog (app/services/whats_new.py).

Each admin account from before the upgrade sees the latest edition one time,
on the first full admin page. A new install does not show it. A close of the
dialog keeps the state on the server, so that it does not open again in
another browser.
"""

import hashlib
import re
from unittest.mock import patch

import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import create_engine, inspect, text

from app import create_app
from app.config import BaseConfig
from app.models import AdminAccount, AdminUser, ApiKey, Invitation
from app.services import whats_new
from app.services.whats_new import Card
from tests.conftest import TestConfig
from tests.test_setup_wizard import CHECK, JELLYFIN, NEW_ADMIN, SCAN, USER_SYNC

REVISION = "20261221_admin_whats_new_seen"
CINEMA = "2026-12-cinema"
LATEST = whats_new.latest_id()
HTMX = {"HX-Request": "true"}
LOADER = 'id="whats-new-loader"'
RAW_KEY = "whats-new-api-test-key"


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


def _latest() -> whats_new.Edition:
    edition = whats_new.latest()
    assert edition is not None
    return edition


def _sign_in(client, account):
    with client.session_transaction() as sess:
        sess["_user_id"] = account.get_id()
        sess["_fresh"] = True
    return client


def _shell(client) -> str:
    response = client.get("/admin")
    assert response.status_code == 200
    return response.get_data(as_text=True)


@pytest.fixture
def existing_admin(session, admin_user):
    """An admin account from before the upgrade (NULL after the migration)."""
    admin_user.whats_new_seen = None
    session.commit()
    return admin_user


# ── The migration ──────────────────────────────────────────────────────────


@pytest.fixture
def old_db(tmp_path):
    """A database at the revision before the migration, with two admins."""
    db_url = f"sqlite:///{tmp_path / 'migration.db'}"

    class Config(BaseConfig):
        TESTING = True
        WTF_CSRF_ENABLED = False
        SQLALCHEMY_DATABASE_URI = db_url

    app = create_app(Config)  # type: ignore[arg-type]
    engine = create_engine(db_url)
    with app.app_context():
        upgrade(revision=f"{REVISION}-1")
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO admin_account (username, password_hash, created_at,"
                    " auth_source, session_token) VALUES"
                    " ('first', 'x', '2026-01-01', 'local', 'token-1'),"
                    " ('second', NULL, '2026-01-01', 'local', 'token-2')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO settings (key, value) VALUES ('admin_username', 'first')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO webauthn_credential (admin_account_id, credential_id,"
                    " public_key, sign_count, name, created_at)"
                    " VALUES (2, X'01', X'02', 0, 'Key', '2026-01-01')"
                )
            )
        yield app, engine
    engine.dispose()


def _columns(engine) -> list[str]:
    return [c["name"] for c in inspect(engine).get_columns("admin_account")]


def test_migration_keeps_null_for_the_existing_admins(old_db):
    app, engine = old_db

    upgrade(revision=REVISION)

    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT username, whats_new_seen FROM admin_account ORDER BY id")
        ).all()
    assert rows == [("first", None), ("second", None)]

    # They see the dialog on their first admin page.
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = "1:token-1"
        sess["_fresh"] = True
    assert LOADER in _shell(client)


def test_migration_down_and_up_again(old_db):
    _, engine = old_db
    upgrade(revision=REVISION)

    downgrade(revision=f"{REVISION}-1")

    assert "whats_new_seen" not in _columns(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM admin_account")).scalar() == 2
        # The rebuild of the table kept the rows that reference it.
        assert (
            conn.execute(text("SELECT count(*) FROM webauthn_credential")).scalar() == 1
        )

    upgrade(revision=REVISION)
    assert "whats_new_seen" in _columns(engine)


def test_migration_skips_a_column_that_exists(old_db):
    """A failed start can leave the column. The next start goes on."""
    _, engine = old_db
    with engine.begin() as conn:
        conn.execute(
            text("ALTER TABLE admin_account ADD COLUMN whats_new_seen VARCHAR")
        )

    upgrade(revision=REVISION)

    assert _columns(engine).count("whats_new_seen") == 1


# ── Who sees it ────────────────────────────────────────────────────────────


def test_existing_admin_sees_it_on_the_first_admin_page(client, existing_admin):
    body = _shell(_sign_in(client, existing_admin))

    assert LOADER in body
    assert 'id="whats-new"' in body
    assert str(_latest().title) in body


def test_admin_who_closed_the_old_edition_sees_the_new_one_once(
    client, admin_user, session
):
    admin_user.whats_new_seen = CINEMA
    session.commit()
    _sign_in(client, admin_user)

    body = _shell(client)
    assert LOADER in body
    assert "New in Wizarr" in body
    assert "More ways to invite, and more help for your guests." in body

    client.post("/whats-new/seen", data={"edition": "2027-01-guests"})

    assert LOADER not in _shell(client)
    session.refresh(admin_user)
    assert admin_user.whats_new_seen == "2027-01-guests"


def test_new_install_through_setup_does_not_show_it(client, session):
    response = client.post(
        "/setup/",
        data={
            "username": "firstadmin",
            "password": "Passw0rd1234",
            "confirm": "Passw0rd1234",
        },
    )

    assert response.status_code == 302
    account = AdminAccount.query.filter_by(username="firstadmin").one()
    assert account.whats_new_seen == LATEST
    # The setup signed the admin in.
    body = _shell(client)
    assert LOADER not in body
    # The account menu still opens it.
    assert 'id="whats-new-button"' in body


def test_new_install_through_every_setup_wizard_step_does_not_show_it(client, session):
    """/setup/, the passkey step, the server, the libraries, the first
    invitation, the page about Wizarr Cloud, Done and "Go to dashboard": then
    the dashboard, as a new admin with the current edition."""
    assert client.post("/setup/", data=NEW_ADMIN).status_code == 302
    account = AdminAccount.query.filter_by(username="owner").one()
    assert account.whats_new_seen == LATEST
    assert client.get("/setup/passkey").status_code == 200
    with patch(CHECK, return_value=(True, "")), patch(USER_SYNC):
        assert client.post("/setup/server", data=JELLYFIN).status_code == 302
    with patch(SCAN, return_value=({"movies": "Movies"}, True)):
        client.post("/setup/libraries/scan")
    assert (
        client.post("/setup/libraries", data={"libraries": ["movies"]}).status_code
        == 302
    )
    assert client.post("/setup/invite", data={"expires": "month"}).status_code == 302
    assert client.get("/setup/cloud").status_code == 200
    assert client.get("/setup/done").status_code == 200

    response = client.post("/setup/finish")

    assert response.headers["Location"].endswith("/admin")
    body = _shell(client)
    assert LOADER not in body
    session.refresh(account)
    assert account.whats_new_seen == LATEST
    content = client.get("/whats-new", headers=HTMX).get_data(as_text=True)
    assert "data-pending" not in content


def test_the_admins_of_the_test_fixtures_are_new_admins(admin_client, admin_user):
    """As on a new install: the dialog does not open in the other tests."""
    assert admin_user.whats_new_seen == LATEST
    assert LOADER not in _shell(admin_client)


def test_a_new_admin_account_starts_at_the_latest_edition(session):
    account = AdminAccount(username="added-later")
    session.add(account)
    session.commit()

    assert account.whats_new_seen == LATEST
    assert whats_new.pending_for(account) is None


def test_sign_in_without_an_account_does_not_open_it(app):
    """Cloudflare Access and DISABLE_BUILTIN_AUTH have no row for the state."""
    with app.app_context():
        assert whats_new.pending_for(AdminUser()) is None


def test_only_the_latest_edition_shows_after_several_releases(
    client, existing_admin, session, monkeypatch
):
    current = _latest()
    editions = (
        whats_new.Edition("2025-old", "Old", "Old intro", current.cards),
        whats_new.Edition("2026-middle", "Middle", "Middle intro", current.cards),
        whats_new.Edition("2027-new", "Brand new things", "New intro", current.cards),
    )
    monkeypatch.setattr(whats_new, "EDITIONS", editions)
    existing_admin.whats_new_seen = "2025-old"
    session.commit()

    body = _shell(_sign_in(client, existing_admin))

    assert LOADER in body
    assert "Brand new things" in body
    assert "Middle intro" not in body
    fragment = client.get("/whats-new", headers=HTMX).get_data(as_text=True)
    assert 'data-edition="2027-new"' in fragment

    # A page from before the upgrade cannot bring an older edition back.
    assert (
        client.post("/whats-new/seen", data={"edition": "2027-new"}).status_code == 204
    )
    assert (
        client.post("/whats-new/seen", data={"edition": "2026-middle"}).status_code
        == 204
    )
    session.refresh(existing_admin)
    assert existing_admin.whats_new_seen == "2027-new"


# ── Dismiss ────────────────────────────────────────────────────────────────


def _csrf_token(client) -> str:
    match = re.search(r'<meta name="csrf-token" content="([^"]+)"', _shell(client))
    assert match
    return match.group(1)


def test_dismiss_needs_the_csrf_token_and_holds_on_every_device(
    app, session, existing_admin
):
    csrf_app = create_app(CsrfConfig)  # type: ignore[arg-type]
    phone = _sign_in(csrf_app.test_client(), existing_admin)
    laptop = _sign_in(csrf_app.test_client(), existing_admin)
    edition = {"edition": LATEST}

    assert phone.post("/whats-new/seen", data=edition).status_code == 400
    session.refresh(existing_admin)
    assert existing_admin.whats_new_seen is None

    response = phone.post(
        "/whats-new/seen", data=edition, headers={"X-CSRFToken": _csrf_token(phone)}
    )

    assert response.status_code == 204
    session.refresh(existing_admin)
    assert existing_admin.whats_new_seen == LATEST
    assert LOADER not in _shell(phone)
    # Another browser of the same admin, and a new session after a sign-out.
    assert LOADER not in _shell(laptop)
    assert LOADER not in _shell(_sign_in(csrf_app.test_client(), existing_admin))


def test_dismiss_refuses_an_unknown_edition(client, existing_admin, session):
    response = _sign_in(client, existing_admin).post(
        "/whats-new/seen", data={"edition": "no-such-edition"}
    )

    assert response.status_code == 400
    session.refresh(existing_admin)
    assert existing_admin.whats_new_seen is None


def test_dismiss_needs_a_signed_in_admin(client, existing_admin, session):
    response = client.post("/whats-new/seen", data={"edition": LATEST})

    assert response.status_code == 302
    session.refresh(existing_admin)
    assert existing_admin.whats_new_seen is None


# ── The content and the menu link ──────────────────────────────────────────


def test_dialog_content_has_the_cards_and_the_footer(admin_client, monkeypatch):
    monkeypatch.setenv("APP_VERSION", "v2026.12.2")

    body = admin_client.get("/whats-new", headers=HTMX).get_data(as_text=True)

    edition = _latest()
    assert f'data-edition="{edition.id}"' in body
    assert body.count("data-step") == len(edition.cards)
    for card in edition.cards:
        assert str(card.action) in body
    assert "Got it" in body
    assert "https://github.com/wizarrrr/wizarr/releases/tag/v2026.12.2" in body
    # Already seen: a close posts nothing.
    assert "data-pending" not in body


def test_reopen_from_the_account_menu_after_a_dismiss(admin_client):
    shell = _shell(admin_client)

    assert LOADER not in shell
    button = re.search(r'<button[^>]*id="whats-new-button"[^>]*>', shell)
    assert button
    assert 'hx-get="/whats-new"' in button.group(0)
    assert 'hx-target="#whats-new-body"' in button.group(0)
    response = admin_client.get("/whats-new", headers=HTMX)
    assert response.status_code == 200
    assert "data-step" in response.get_data(as_text=True)


def test_pending_content_posts_its_close(client, existing_admin):
    body = (
        _sign_in(client, existing_admin)
        .get("/whats-new", headers=HTMX)
        .get_data(as_text=True)
    )

    assert "data-pending" in body
    assert 'data-seen-url="/whats-new/seen"' in body


def test_each_show_me_link_opens_a_page(admin_client, session):
    for card in _latest().cards:
        if card.external:
            continue
        response = admin_client.get(card.url, headers=HTMX)
        assert response.status_code == 200, card.url


def test_the_edition_has_five_cards_and_the_idea_comes_last(admin_client):
    body = admin_client.get("/whats-new", headers=HTMX).get_data(as_text=True)

    assert [edition.id for edition in whats_new.EDITIONS] == [CINEMA, "2027-01-guests"]
    assert re.findall(r"<h3[^>]*>([^<]+)</h3>", body) == [
        "One link for several people",
        "Emails to your guests",
        "A better guide",
        "Two more servers",
        "An idea: Wizarr Cloud",
    ]
    assert body.count("Show me") == 4
    assert body.count("Tell us") == 1


@pytest.mark.parametrize("tab", ["mailing", "wizard"])
def test_settings_open_on_the_page_of_a_card(admin_client, tab):
    assert f"/settings?tab={tab}" in [card.url for card in _latest().cards]

    page = admin_client.get(f"/settings?tab={tab}", headers=HTMX).get_data(as_text=True)

    assert f"tabs('{tab}')" in page
    assert page.count('hx-trigger="load,click"') == 1


@pytest.mark.parametrize("tab", ["", "nothing", "');alert(1)//"])
def test_settings_open_on_general_for_an_unknown_page(admin_client, tab):
    response = admin_client.get("/settings", query_string={"tab": tab}, headers=HTMX)

    page = response.get_data(as_text=True)
    assert "tabs('general')" in page
    assert "alert(1)" not in page


# ── A card with a link to another site ─────────────────────────────────────


def _card(**values) -> Card:
    return Card(id="c", title="Title", text="Text", visual="cloud", **values)


def test_the_cloud_card_is_a_plain_link_to_a_new_tab(admin_client):
    body = admin_client.get("/whats-new", headers=HTMX).get_data(as_text=True)

    [link] = re.findall(r'<a [^>]*href="https://wizarr\.dev[^>]*>', body)
    assert 'href="https://wizarr.dev/cloud?from=whats-new"' in link
    assert 'target="_blank"' in link
    # The other site does not get the address of this server.
    assert 'rel="noopener noreferrer"' in link
    # It loads nothing here, and it does not close the dialog.
    assert not re.search(r"hx-|data-dialog-close|data-whats-new-show", link)
    assert body.count("wizarr.dev/") == 1


def test_a_card_opens_another_site_only_with_https():
    assert _card(url="https://example.com/page", external=True).external


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/page",
        "HTTP://example.com/page",
        "javascript:alert(1)",
        "//example.com/page",
        "https:///page",
        "https:example.com",
        "/users",
        "",
    ],
)
def test_a_card_refuses_another_site_without_https(url):
    with pytest.raises(ValueError, match="https"):
        _card(url=url, external=True)


@pytest.mark.parametrize("url", ["https://example.com/page", "//example.com", ""])
def test_a_card_without_the_external_mark_stays_in_wizarr(url):
    with pytest.raises(ValueError, match="path"):
        _card(url=url)


def test_content_without_htmx_goes_to_the_admin_page(admin_client):
    response = admin_client.get("/whats-new")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin")


# ── Where it never shows ───────────────────────────────────────────────────


def test_not_in_htmx_fragments(client, existing_admin):
    _sign_in(client, existing_admin)

    for path in ("/home", "/users", "/invites", "/settings/servers", "/profile"):
        body = client.get(path, headers=HTMX).get_data(as_text=True)
        assert "whats-new" not in body, path


def test_not_on_public_pages(client, existing_admin, session):
    session.add(Invitation(code="WHATSNEW1"))
    session.commit()

    for path in ("/login", "/j/WHATSNEW1"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "whats-new" not in response.get_data(as_text=True), path


def test_not_for_api_key_requests(client, existing_admin, session):
    session.add(
        ApiKey(
            name="whats-new",
            key_hash=hashlib.sha256(RAW_KEY.encode()).hexdigest(),
            created_by_id=existing_admin.id,
            is_active=True,
        )
    )
    session.commit()
    headers = {"X-API-Key": RAW_KEY, **HTMX}

    assert client.get("/whats-new", headers=headers).status_code == 302
    assert (
        client.post(
            "/whats-new/seen", data={"edition": LATEST}, headers=headers
        ).status_code
        == 302
    )
    response = client.get("/api/status", headers={"X-API-Key": RAW_KEY})
    assert response.is_json
    session.refresh(existing_admin)
    assert existing_admin.whats_new_seen is None


# ── Release notes ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("version", "url"),
    [
        ("v2026.12.2", "https://github.com/wizarrrr/wizarr/releases/tag/v2026.12.2"),
        ("2026.12.2", "https://github.com/wizarrrr/wizarr/releases/tag/v2026.12.2"),
        ("dev", "https://github.com/wizarrrr/wizarr/releases"),
        ("latest", "https://github.com/wizarrrr/wizarr/releases"),
        ("", "https://github.com/wizarrrr/wizarr/releases"),
    ],
)
def test_release_notes_url(version, url):
    assert whats_new.release_notes_url(version) == url

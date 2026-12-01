"""A GET request does not change data.

A link on another site can make a browser send a GET request with the
Wizarr cookies (SameSite=Lax), and the CSRF check covers only POST, PUT,
PATCH and DELETE. So the routes that change data take another method.
"""

import re
from unittest.mock import patch

import pytest
from sqlalchemy import event

from app import create_app
from app.extensions import db
from app.models import MediaServer, User
from tests.conftest import TestConfig

SYNC = "app.services.media.service.sync_users"
META_TOKEN = re.compile(r'<meta name="csrf-token" content="([^"]+)"')


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


@pytest.fixture
def users(session):
    server = MediaServer(name="J", server_type="jellyfin", url="http://j.lan")
    session.add(server)
    session.flush()
    rows = [
        User(
            username=name,
            email=f"{name}@example.com",
            token=name,
            code="C",
            server_id=server.id,
        )
        for name in ("ann", "ben")
    ]
    session.add_all(rows)
    session.commit()
    return [row.id for row in rows]


class _Writes:
    """The INSERT, UPDATE and DELETE statements of the requests in the block."""

    def __init__(self):
        self.statements: list[str] = []

    def _capture(self, _conn, _cursor, statement, *_args):
        if re.match(r"\s*(INSERT|UPDATE|DELETE)", statement, re.IGNORECASE):
            self.statements.append(statement)

    def __enter__(self):
        event.listen(db.engine, "before_cursor_execute", self._capture)
        return self

    def __exit__(self, *_exc):
        event.remove(db.engine, "before_cursor_execute", self._capture)


@pytest.mark.parametrize(
    "path",
    [
        "/users/table?delete={first}",
        "/users/table?delete_multi={first},{second}",
        "/hx/users/sync",
        "/hx/users/sync?force=1",
    ],
)
def test_get_of_a_former_action_changes_no_data(admin_client, users, path):
    url = path.format(first=users[0], second=users[1])

    with (
        patch("app.blueprints.admin.routes.delete_user") as delete_user,
        patch(SYNC) as sync,
        _Writes() as writes,
    ):
        response = admin_client.get(url)

    assert response.status_code in (200, 405)
    delete_user.assert_not_called()
    sync.assert_not_called()
    assert writes.statements == []
    assert User.query.count() == 2


def test_user_sync_refuses_get(admin_client):
    assert admin_client.get("/hx/users/sync").status_code == 405


def test_user_sync_works_with_post_and_the_token(app, session, admin_user, users):
    csrf_app = create_app(CsrfConfig)  # type: ignore[arg-type]
    browser = csrf_app.test_client()
    with browser.session_transaction() as sess:
        sess["_user_id"] = admin_user.get_id()
        sess["_fresh"] = True
    token = META_TOKEN.search(browser.get("/admin").get_data(as_text=True)).group(1)

    with patch(SYNC, return_value=True) as sync:
        refused = browser.post("/hx/users/sync?force=1")
        done = browser.post("/hx/users/sync?force=1", headers={"X-CSRFToken": token})

    assert refused.status_code == 400
    assert done.status_code == 200
    assert done.headers["HX-Trigger"] == "refreshUserTable"
    sync.assert_called_once_with(force=True)


def test_users_page_calls_the_sync_with_post(admin_client):
    body = admin_client.get("/users", headers={"HX-Request": "true"}).get_data(
        as_text=True
    )

    assert 'hx-post="/hx/users/sync"' in body
    assert 'hx-get="/hx/users/sync' not in body


def test_wizard_start_runs_the_importer_after_a_signup(client, session):
    with client.session_transaction() as sess:
        sess["wizard_access"] = "CODE1234"

    with patch("app.blueprints.wizard.routes.run_all_importers") as importer:
        client.get("/wizard/")

    importer.assert_called_once()


def test_wizard_start_does_not_run_the_importer_for_an_admin(admin_client):
    with patch("app.blueprints.wizard.routes.run_all_importers") as importer:
        assert admin_client.get("/wizard/").status_code == 302

    importer.assert_not_called()

"""Counts on the Users page use the plural forms of the catalog (ngettext).

The templates built the plural with {% if n != 1 %}s{% endif %}, and Jinja
put a space before the "s": "2 user s", "4 day s".
"""

import datetime
import re

import pytest

from app.models import ExpiredUser, MediaServer, User

NOW = datetime.datetime.now(datetime.UTC)
SPLIT_PLURAL = re.compile(r"\b(day|user)\s+s\b")


def _server(session):
    server = MediaServer(name="Plurals", server_type="jellyfin", url="http://jf")
    session.add(server)
    session.commit()
    return server


def _expiring_user(session, server, name, days):
    session.add(
        User(
            token=f"t-{name}",
            username=name,
            email=f"{name}@example.com",
            code=name.upper(),
            server_id=server.id,
            expires=NOW + datetime.timedelta(days=days, hours=1),
        )
    )
    session.commit()


def _users_page(client):
    response = client.get("/users", headers={"HX-Request": "true"})
    assert response.status_code == 200
    return response.get_data(as_text=True)


def test_expiring_users_count_and_days_left_use_plural_forms(admin_client, session):
    server = _server(session)
    _expiring_user(session, server, "soon", days=1)
    _expiring_user(session, server, "later", days=3)

    body = _users_page(admin_client)

    assert "2 users expiring within the next week" in body
    assert ">1 day</span>" in body
    assert ">3 days</span>" in body
    assert not SPLIT_PLURAL.search(body)


def test_one_expiring_user_is_singular(admin_client, session):
    _expiring_user(session, _server(session), "single", days=2)

    body = _users_page(admin_client)

    assert "1 user expiring within the next week" in body
    assert not SPLIT_PLURAL.search(body)


@pytest.mark.parametrize(
    ("count", "summary"),
    [(1, "1 expired user in total"), (2, "2 expired users in total")],
)
def test_expired_users_total_uses_plural_forms(admin_client, session, count, summary):
    for i in range(count):
        session.add(
            ExpiredUser(original_user_id=i + 1, username=f"gone_{i}", expired_at=NOW)
        )
    session.commit()

    response = admin_client.get("/expired-users/table")

    assert response.status_code == 200
    assert summary in response.get_data(as_text=True)

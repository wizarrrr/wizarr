"""
Timestamps are stored as UTC and must be shown, and edited, in local time.

Covers the shared conversion helpers, both date filters, and the user edit
modal's expiry field, which has to round-trip: the value it renders in local
time must be stored back as the same UTC instant.
"""

import datetime
from zoneinfo import ZoneInfo

import pytest

from app import jinja_filters
from app.extensions import db
from app.models import Identity, MediaServer, User

EDMONTON = ZoneInfo("America/Edmonton")


def _naive(*args):
    """A naive wall-clock datetime, the way SQLite hands stored values back."""
    return datetime.datetime(*args, tzinfo=datetime.UTC).replace(tzinfo=None)


@pytest.fixture
def edmonton(monkeypatch):
    monkeypatch.setattr(jinja_filters, "_LOCAL_TIMEZONE", EDMONTON)


def test_to_local_treats_naive_as_utc(edmonton):
    # January 2025: Edmonton was MST, UTC-7 (past dates, so tzdata rule changes cannot move them)
    local = jinja_filters.to_local(_naive(2025, 1, 15, 7, 0))
    assert (local.hour, local.utcoffset()) == (0, datetime.timedelta(hours=-7))


def test_to_local_leaves_non_datetimes_alone(edmonton):
    day = datetime.date(2025, 1, 15)
    assert jinja_filters.to_local(day) is day
    assert jinja_filters.to_local("soon") == "soon"


def test_local_to_utc_round_trips(edmonton):
    stored = datetime.datetime(2025, 7, 1, 5, 30, tzinfo=datetime.UTC)
    shown = jinja_filters.to_local(stored).replace(tzinfo=None)
    assert shown == _naive(2025, 6, 30, 23, 30)  # MDT, UTC-6
    assert jinja_filters.local_to_utc(shown) == stored


def test_local_to_utc_keeps_explicit_offset(edmonton):
    aware = datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC)
    assert jinja_filters.local_to_utc(aware) == aware


def test_human_date_renders_local_time(edmonton):
    assert (
        jinja_filters.human_date(_naive(2025, 1, 15, 7, 0))
        == "Jan 15, 2025 at 12:00 AM"
    )


def test_local_date_renders_local_time(edmonton):
    assert (
        jinja_filters.local_date(_naive(2025, 1, 15, 7, 0), "%Y-%m-%d %H:%M")
        == "2025-01-15 00:00"
    )


@pytest.mark.parametrize(
    ("lang", "shown"), [("en", "Jan 14, 2025"), ("fr", "14 janv. 2025")]
)
def test_localized_date_uses_local_time_and_locale(app, edmonton, lang, shown):
    # 03:00 UTC on Jan 15 is 20:00 MST on Jan 14.
    with app.test_request_context(f"/?lang={lang}"):
        assert jinja_filters.localized_date(_naive(2025, 1, 15, 3, 0)) == shown


def test_user_details_show_the_joined_date_not_the_raw_timestamp(
    admin_client, session, edmonton
):
    identity = Identity(
        primary_username="joined", created_at=_naive(2025, 1, 15, 3, 0, 46, 825771)
    )
    session.add(identity)
    session.flush()
    user = User(
        token="t-joined",
        username="joined",
        email="joined@example.com",
        code="JOINED",
        identity_id=identity.id,
    )
    session.add(user)
    session.commit()

    page = admin_client.get(
        f"/user/{user.id}", headers={"HX-Request": "true"}
    ).get_data(as_text=True)

    assert "Jan 14, 2025" in page
    assert "825771" not in page


def test_user_modal_expiry_round_trips_in_local_time(admin_client, app, edmonton):
    with app.app_context():
        server = MediaServer(
            name="TZ Server", server_type="jellyfin", url="http://tz", api_key="k"
        )
        db.session.add(server)
        db.session.commit()
        user = User(
            token="t-tz",
            username="user_tz",
            email="tz@example.com",
            code="TZCODE",
            expires=_naive(2025, 1, 15, 7, 0),  # 00:00 MST
            server_id=server.id,
        )
        db.session.add(user)
        db.session.commit()
        user_id = user.id

    modal = admin_client.get(
        f"/user/{user_id}", headers={"HX-Request": "true"}
    ).data.decode("utf-8")
    assert 'value="2025-01-15T00:00"' in modal

    # The admin types midnight local on Mar 1 (MST); that is 07:00 UTC.
    admin_client.post(f"/user/{user_id}", data={"expires": "2025-03-01T00:00"})

    with app.app_context():
        saved_user = db.session.get(User, user_id)
        assert saved_user is not None
        saved = saved_user.expires
        assert saved.replace(tzinfo=None) == _naive(2025, 3, 1, 7, 0)


def test_user_modal_unchanged_expiry_survives_dst_fall_back(
    admin_client, app, edmonton
):
    # 08:30Z on 2025-11-02 is the second 01:30 (MST); the form value alone is ambiguous.
    stored = _naive(2025, 11, 2, 8, 30)
    with app.app_context():
        server = MediaServer(
            name="DST Server", server_type="jellyfin", url="http://dst", api_key="k"
        )
        db.session.add(server)
        db.session.commit()
        user = User(
            token="t-dst",
            username="user_dst",
            email="dst@example.com",
            code="DSTCODE",
            expires=stored,
            server_id=server.id,
        )
        db.session.add(user)
        db.session.commit()
        user_id = user.id

    admin_client.post(f"/user/{user_id}", data={"expires": "2025-11-02T01:30"})

    with app.app_context():
        saved_user = db.session.get(User, user_id)
        assert saved_user is not None
        assert saved_user.expires.replace(tzinfo=None) == stored


def test_resolver_prefers_localtime_link_over_tzname(monkeypatch):
    """Without TZ, an abbreviation like "MST" must not win over the host zone."""
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(jinja_filters.time, "tzname", ("MST", "MDT"))
    monkeypatch.setattr(jinja_filters.time, "daylight", 1)
    monkeypatch.setattr(jinja_filters, "_zone_from_localtime_link", lambda: EDMONTON)

    assert jinja_filters._resolve_local_timezone() is EDMONTON


def test_resolver_does_not_use_tzname_abbreviation_when_dst_applies(monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(jinja_filters.time, "tzname", ("MST", "MDT"))
    monkeypatch.setattr(jinja_filters.time, "daylight", 1)
    monkeypatch.setattr(jinja_filters, "_zone_from_localtime_link", lambda: None)

    assert jinja_filters._resolve_local_timezone() != ZoneInfo("MST")


def test_zone_from_localtime_link_reads_the_symlink(monkeypatch):
    monkeypatch.setattr(
        jinja_filters.os.path,
        "realpath",
        lambda _p: "/usr/share/zoneinfo/America/Edmonton",
    )
    assert jinja_filters._zone_from_localtime_link() == EDMONTON


def test_zone_from_localtime_link_ignores_non_zoneinfo_target(monkeypatch):
    monkeypatch.setattr(jinja_filters.os.path, "realpath", lambda _p: "/etc/localtime")
    assert jinja_filters._zone_from_localtime_link() is None


@pytest.mark.parametrize(
    ("lang", "expected"),
    [("en", "Jan 15, 2025, 8:13\u202fAM"), ("fr", "15 janv. 2025, 08:13")],
)
def test_localized_datetime_follows_the_page_language(app, edmonton, lang, expected):
    from flask_babel import force_locale

    # 15:13 UTC is 08:13 in Edmonton (MST, UTC-7; a past date, so tzdata
    # rule changes cannot move it).
    with app.test_request_context("/"), force_locale(lang):
        assert jinja_filters.localized_datetime(_naive(2025, 1, 15, 15, 13)) == (
            expected
        )


def test_person_activity_and_expired_users_show_localized_dates(
    admin_client, session, edmonton
):
    from app.models import ActivitySession, ExpiredUser

    server = MediaServer(name="Dates", server_type="jellyfin", url="http://d.local")
    session.add(server)
    session.flush()
    user = User(token="t-date", username="dated", code="None", server_id=server.id)
    session.add(user)
    session.flush()
    session.add(
        ActivitySession(
            server_id=server.id,
            session_id="date-1",
            user_name="dated",
            media_title="Film",
            started_at=_naive(2025, 1, 15, 15, 13),
            active=False,
            wizarr_user_id=user.id,
        )
    )
    session.add(
        ExpiredUser(
            original_user_id=777,
            username="gone",
            expired_at=_naive(2025, 1, 14, 16, 5),
        )
    )
    session.commit()
    hx = {"HX-Request": "true"}

    person = admin_client.get(f"/user/{user.id}", headers=hx).get_data(as_text=True)
    expired = admin_client.get("/expired-users/table", headers=hx).get_data(
        as_text=True
    )

    assert "2025-01-15 08:13" not in person
    assert "Jan 15, 2025, 8:13" in person
    assert "2025-01-14 09:05" not in expired
    assert "Jan 14, 2025, 9:05" in expired

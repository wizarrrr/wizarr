"""The markup of the Activity pages (redesign "Cinema").

The admin shell loads /activity/ into #content with htmx, so the page is a
fragment for htmx. The tabs, the table and the settings use the component
macros and the design tokens, and the page JS is in js/pages/.
"""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.extensions import db
from app.models import HistoricalImportJob
from tests.activity.conftest import add_session

HX = {"HX-Request": "true"}
TEMPLATES = Path(__file__).resolve().parents[2] / "app/activity/templates"
INLINE_SCRIPT = re.compile(
    r"<script(?![^>]*\bsrc=)(?![^>]*application/json)[^>]*>(.*?)</script>", re.S
)
OLD_COLOURS = re.compile(
    r"\b(?:dark:|(?:bg|text|border)-(?:gray|blue|indigo|green|orange|red|primary)\b)"
)


def _html(response):
    assert response.status_code == 200
    return response.get_data(as_text=True)


@pytest.mark.parametrize(
    "path", sorted(TEMPLATES.rglob("*.html")), ids=lambda p: p.name
)
def test_templates_use_tokens_and_keep_scripts_in_page_modules(path):
    source = path.read_text()

    assert not OLD_COLOURS.search(source)
    assert "onclick=" not in source
    for script in INLINE_SCRIPT.findall(source):
        assert len(script.strip().splitlines()) <= 20


def test_activity_page_is_a_fragment_for_htmx(admin_client):
    body = _html(admin_client.get("/activity/", headers=HX))

    assert "<html" not in body
    assert re.search(r"<h1[^>]*>\s*Activity\s*</h1>", body)
    assert "x-data=\"tabs('dashboard', 'activity-tab-body')\"" in body
    assert 'id="activity-tab-body"' in body
    assert 'hx-get="/activity/dashboard"' in body
    assert 'hx-get="/activity/history"' in body
    assert 'id="global-time-range"' in body
    assert "chart.js@4.4.0/dist/chart.umd.min.js" in body
    # The admin shell loads the page modules; a fragment does not.
    assert "js/pages/activity-" not in body


def test_activity_page_without_htmx_is_a_full_page_with_its_modules(admin_client):
    body = _html(admin_client.get("/activity/"))

    assert "<html" in body
    assert "js/pages/activity-dashboard.js" in body
    assert "js/pages/activity-history.js" in body


def test_dashboard_labels_each_number_and_uses_plural_forms(app, server, admin_client):
    now = datetime.now(UTC)
    add_session(server.id, "a", now - timedelta(hours=1), media_title="Solo")
    add_session(server.id, "b", now - timedelta(hours=2), media_title="Twice")
    add_session(server.id, "c", now - timedelta(hours=3), media_title="Twice")
    db.session.commit()

    body = _html(admin_client.get("/activity/dashboard?days=7"))

    # Each number has its own label (not "SessionsUsersStream Time").
    for label in ("Sessions", "Users", "Stream Time", "Total Sessions"):
        assert re.search(
            rf"<dt[^>]*>\s*(?:<svg.*?</svg>\s*)?{label}\s*</dt>", body, re.S
        )
    assert "1 play" in body
    assert "2 plays" in body
    assert "3 sessions" in body

    data = json.loads(
        re.search(r'id="dashboard-chart-data"[^>]*>(.*?)</script>', body, re.S).group(1)
    )
    assert data["sessions_label"] == "Sessions"
    assert data["media_type_labels"] == ["Movies"]
    assert data["media_type_data"] == [3]
    assert len(data["hourly_data"]) == 24
    assert len(data["weekday_data"]) == 7


def test_history_table_shows_playback_as_badges_and_pages_as_buttons(
    app, server, admin_client
):
    now = datetime.now(UTC)
    for index in range(21):
        add_session(server.id, f"s{index}", now - timedelta(hours=index + 1))
    live = add_session(server.id, "live", now, active=True, duration_ms=None)
    live.set_transcoding_info({"is_transcoding": True, "transcoding_speed": 1.5})
    db.session.commit()

    body = _html(admin_client.get("/activity/grid"))

    assert 'class="data-table"' in body
    assert 'data-label="Playback"' in body
    assert "Transcoding" in body
    assert "1.5x" in body
    assert "Live" in body
    assert "data-live-timer" in body
    assert "Unknown" in body  # no stream details
    assert "Showing 1 to 20 of 22 sessions" in body
    assert 'data-activity-page="2"' in body
    assert 'aria-current="page"' in body
    assert f'hx-get="/activity/session/{live.id}/details"' in body
    assert 'hx-target="#session-detail-body"' in body


def test_history_tab_has_the_filters_and_the_session_dialog(admin_client, server):
    body = _html(admin_client.get("/activity/history"))

    for element_id in (
        "user-search",
        "server-filter",
        "media-type-filter",
        "sort-order",
        "activity-refresh-button",
        "activity-refresh-pending",
        "activity-table-container",
    ):
        assert f'id="{element_id}"' in body
    assert '<dialog id="session-detail"' in body
    assert 'id="session-detail-body"' in body
    assert "Activity Server" in body


def test_session_details_is_a_fragment(app, server, admin_client):
    row = add_session(server.id, "d", datetime.now(UTC), media_title="Big Film")
    row.set_transcoding_info({"direct_play": True, "video_codec": "h264"})
    db.session.commit()

    body = _html(admin_client.get(f"/activity/session/{row.id}/details"))

    assert "<html" not in body
    assert "Big Film" in body
    assert "Direct Play" in body
    assert "h264" in body
    assert "Raw stream payload" in body
    assert "data-dialog-close" in body


def test_session_details_needs_a_session_and_a_login(app, server, client, admin_user):
    assert client.get("/activity/session/1/details").status_code == 302

    with client.session_transaction() as sess:
        sess["_user_id"] = admin_user.get_id()
    assert client.get("/activity/session/999999/details").status_code == 404


def test_settings_are_cards_and_ask_before_a_delete(admin_client, server):
    body = _html(admin_client.get("/activity/settings", headers=HX))

    assert "<h1" not in body
    assert body.count('name="csrf_token"') == 3
    delete = re.search(r"<form[^>]*delete-activity-data[^>]*>", body, re.S).group(0)
    assert "hx-confirm=" in delete
    assert "data-confirm-dialog" in delete
    assert 'id="historical-server-id"' in body
    assert 'hx-get="/activity/settings/historical-jobs"' in body


def test_import_jobs_show_the_state_as_a_badge_and_ask_before_a_delete(
    app, server, admin_client
):
    db.session.add(
        HistoricalImportJob(server_id=server.id, days_back=1, status="failed")
    )
    db.session.commit()

    body = _html(admin_client.get("/activity/settings/historical-jobs"))

    assert re.search(r'<span class="badge[^"]*text-danger[^>]*>.*?Failed', body, re.S)
    assert "1 day" in body
    delete = re.search(r"<form[^>]*/delete[^>]*>", body, re.S).group(0)
    assert "hx-confirm=" in delete
    assert "data-confirm-dialog" in delete

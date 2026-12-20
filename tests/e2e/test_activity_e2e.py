"""The Activity page in a browser: tabs, charts, history table and dialog.

The admin shell loads /activity into #content. A stub replaces Chart.js from
the CDN, so the test runs without the network and can read the chart
configurations. The app runs in a thread of this process, on the database of
the session app.
"""

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import ActivitySession, MediaServer
from tests.conftest import TestConfig

VENDOR = Path(__file__).resolve().parents[2] / "app/static/js/vendor"

pytestmark = pytest.mark.skipif(
    not (VENDOR / "alpine.min.js").exists() or not (VENDOR / "htmx.min.js").exists(),
    reason="run npm --prefix app/static run build first",
)

# Records each chart. A destroyed chart stays in the list with destroyed=true.
CHART_STUB = """
window.Chart = class {
  static made = [];
  static getChart(canvas) {
    return window.Chart.made.find((c) => c.canvas === canvas && !c.destroyed);
  }
  constructor(canvas, config) {
    this.canvas = canvas;
    this.config = config;
    this.destroyed = false;
    window.Chart.made.push(this);
  }
  destroy() { this.destroyed = true; }
};
"""

LIVE_CHARTS = (
    "() => window.Chart ? window.Chart.made.filter((c) => !c.destroyed).length : 0"
)
LINE_COLOUR = """() => {
  const line = window.Chart.made.find((c) => !c.destroyed && c.config.type === 'line');
  return line && line.config.options.scales.y.ticks.color;
}"""
LINE_BORDER = """() => window.Chart.made
  .find((c) => !c.destroyed && c.config.type === 'line')
  .config.data.datasets[0].borderColor"""
TOKEN = (
    "(name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim()"
)


@pytest.fixture(scope="module")
def app_url(app):
    server = make_server("127.0.0.1", 0, create_app(TestConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def sessions(session):
    server = MediaServer(
        name="Den", server_type="jellyfin", url="http://127.0.0.1:9", verified=True
    )
    session.add(server)
    session.flush()
    now = datetime.now(UTC)
    rows = [
        ActivitySession(
            server_id=server.id,
            session_id=f"s{index}",
            user_name="alice",
            media_title=f"Film {index}",
            media_type="movie",
            started_at=now - timedelta(hours=index + 1),
            active=False,
            duration_ms=1_200_000,
        )
        for index in range(3)
    ]
    session.add_all(rows)
    session.flush()
    for row in rows:
        row.reference_id = row.id
    session.commit()
    return rows


@pytest.fixture
def activity(page: Page, app_url, admin_user, sessions):
    page.route(
        "**/chart.umd.min.js",
        lambda route: route.fulfill(
            content_type="application/javascript", body=CHART_STUB
        ),
    )
    page.goto(f"{app_url}/login")
    page.fill("#username", "testadmin")
    page.fill("#password", "TestPass123")
    page.click("#password-login")
    page.wait_for_url(lambda url: "/login" not in url)
    # After the sign-in the browser is on /admin: a new hash alone does not
    # load the page again.
    page.goto(f"{app_url}/admin#activity")
    page.reload()
    page.wait_for_function(f"({LIVE_CHARTS})() === 4")
    return page


def test_dashboard_charts_use_the_tokens_and_follow_the_theme(activity: Page):
    muted = activity.evaluate(TOKEN, "--c-fg-muted")
    assert activity.evaluate(LINE_COLOUR) == muted
    accent = activity.evaluate(TOKEN, "--c-accent")
    assert activity.evaluate(LINE_BORDER) == accent

    activity.evaluate("() => document.documentElement.classList.toggle('dark')")
    other = activity.evaluate(TOKEN, "--c-fg-muted")
    assert other != muted
    activity.wait_for_function(f"({LINE_COLOUR})() === {other!r}")
    # The new charts replace the old ones on the same canvases.
    assert activity.evaluate(LIVE_CHARTS) == 4


def test_a_new_time_range_draws_the_charts_again(activity: Page):
    activity.select_option("#global-time-range", "30")

    activity.wait_for_function(
        "() => window.Chart.made.filter((c) => c.destroyed).length >= 4"
    )
    activity.wait_for_function(f"({LIVE_CHARTS})() === 4")


def test_history_tab_and_session_dialog(activity: Page):
    dashboard = activity.get_by_role("tab", name="Dashboard")
    history = activity.get_by_role("tab", name="History")
    expect(dashboard).to_have_attribute("aria-selected", "true")

    history.click()
    expect(history).to_have_attribute("aria-selected", "true")
    expect(activity.locator("#global-time-range")).to_be_hidden()
    table = activity.locator("#activity-table-container table")
    expect(table).to_be_visible()
    expect(table.locator("tbody tr")).to_have_count(3)

    activity.get_by_role("button", name="View session details").first.click()
    dialog = activity.locator("#session-detail")
    expect(dialog).to_have_attribute("open", "")
    expect(dialog.get_by_text("Film 0", exact=True)).to_be_visible()
    activity.keyboard.press("Escape")
    expect(dialog).not_to_have_attribute("open", "")

    # A filter loads the table again.
    activity.fill("#user-search", "nobody")
    expect(activity.get_by_text("No activity found")).to_be_visible()

    # Back to the dashboard: the module draws the charts of the new tab.
    dashboard.click()
    activity.wait_for_function(f"({LIVE_CHARTS})() === 4")

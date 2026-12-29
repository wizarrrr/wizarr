"""The blocks "Get the app" and "Slideshow" of the guide in a browser.

The app runs in a thread of this process, on the database of the session app.
The pictures come from page.route(): no test uses the network.
"""

import re
import threading
from pathlib import Path

import frontmatter
import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import MediaServer, Settings, WizardStep
from app.services.app_links import APP_LINKS
from tests.conftest import TestConfig

ROOT = Path(__file__).resolve().parents[2]
VENDOR = ROOT / "app/static/js/vendor"
EXTERNAL = "https://media.example.org"
PICTURES = "https://pictures.example.org"
SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600"><rect width="800" height="600" fill="teal"/></svg>'

pytestmark = pytest.mark.skipif(
    not (VENDOR / "htmx.min.js").exists(),
    reason="run npm --prefix app/static run build first",
)

IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Mobile/15E148 Safari/604.1"
ANDROID = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Mobile Safari/537.36"
MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15"
WINDOWS = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
LINUX = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
CHROMEBOOK = "Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
SAMSUNG_TV = "Mozilla/5.0 (SMART-TV; LINUX; Tizen 8.0) AppleWebKit/537.36 (KHTML, like Gecko) 108.0.5359.1/8.0 TV Safari/537.36"
FIRE_TABLET = "Mozilla/5.0 (Linux; Android 11; KFTRWI) AppleWebKit/537.36 (KHTML, like Gecko) Silk/140.1 like Chrome/140.0.0.0 Safari/537.36"


@pytest.fixture(scope="module")
def app_url(app):
    server = make_server("127.0.0.1", 0, create_app(TestConfig), threaded=True)  # type: ignore[arg-type]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def guide(app_url, session):
    """Make a guide that is open for everyone. Give the page of its first step."""

    def make(
        *steps: str,
        external: str | None = EXTERNAL,
        server_type: str = "jellyfin",
        **fields,
    ) -> str:
        session.add(Settings(key="wizard_acl_enabled", value="false"))
        session.add(
            MediaServer(
                name="Family",
                server_type=server_type,
                url="http://jellyfin.lan",
                external_url=external,
            )
        )
        session.add_all(
            WizardStep(
                server_type=server_type,
                category="post_invite",
                position=position,
                markdown=markdown,
                **fields,
            )
            for position, markdown in enumerate(steps)
        )
        session.commit()
        return f"{app_url}/wizard/{server_type}/0"

    return make


@pytest.fixture
def visit(browser):
    """Open a page as a device. Playwright has no setting for the touch points."""
    contexts = []

    def visit(url: str, user_agent: str, touch_points: int = 0, **options) -> Page:
        context = browser.new_context(user_agent=user_agent, **options)
        contexts.append(context)
        context.add_init_script(
            "Object.defineProperty(navigator, 'maxTouchPoints',"
            f" {{ get: () => {touch_points} }})"
        )
        page = context.new_page()
        page.errors = []  # type: ignore[attr-defined]
        page.on("pageerror", lambda error: page.errors.append(str(error)))  # type: ignore[attr-defined]
        page.goto(url)
        return page

    yield visit
    for context in contexts:
        context.close()


def _groups(page: Page) -> list[str]:
    return page.locator("[data-device-group]").evaluate_all(
        "groups => groups.map((group) => group.dataset.deviceGroup)"
    )


# ─── Get the app ──────────────────────────────────────────────────────

STEP = "# Download\n\n{{ widget:get_the_app }}"


@pytest.mark.parametrize(
    ("user_agent", "touch_points", "device", "name"),
    [
        pytest.param(IPHONE, 5, "iphone", "iPhone", id="iphone"),
        pytest.param(ANDROID, 5, "android", "Android phone or tablet", id="android"),
        pytest.param(MAC, 5, "ipad", "iPad", id="ipad"),
        pytest.param(MAC, 0, "mac", "Mac", id="mac"),
        pytest.param(WINDOWS, 10, "windows", "Windows computer", id="windows"),
        pytest.param(LINUX, 0, "linux", "Linux computer", id="linux"),
    ],
)
def test_the_device_of_the_guest_is_first(
    guide, visit, user_agent, touch_points, device, name
):
    page = visit(guide(STEP), user_agent, touch_points)
    place = page.locator("[data-this-device]")

    expect(place.get_by_role("heading", name="On this device")).to_be_visible()
    expect(place.locator("[data-device-name]")).to_have_text(name)
    expect(place.get_by_role("link", name="Get the app")).to_have_attribute(
        "href", APP_LINKS["jellyfin"][device]
    )
    # The TVs come next. This device is not in the list a second time.
    assert _groups(page) == ["tv", "phone", "computer"]
    expect(page.locator(f'[data-device="{device}"]')).to_have_count(0)

    first = place.get_by_role("link").first
    if device in ("mac", "windows", "linux"):
        # On a computer, the first choice is the browser.
        expect(first).to_have_text("Open in your browser")
        expect(first).to_have_attribute("href", EXTERNAL)
        expect(page.locator('[data-device="browser"]')).to_have_count(0)
    else:
        expect(first).to_have_text("Get the app")
        expect(page.locator('[data-device="browser"]')).to_be_visible()
    expect(first).to_have_class(re.compile(r"\bbtn-primary\b"))
    expect(place.locator(".btn-primary:visible")).to_have_count(1)
    assert page.errors == []


@pytest.mark.parametrize("server_type", ["plex", "jellyfin", "emby"])
@pytest.mark.parametrize("user_agent", [IPHONE, ANDROID], ids=["iphone", "android"])
def test_a_phone_shows_the_button_without_a_scroll(
    guide, visit, user_agent, server_type
):
    step = frontmatter.load(str(ROOT / "wizard_steps" / server_type / "02_download.md"))
    # The second of three steps, so the page also has the button "Previous".
    url = guide("# Welcome", step.content, "# Tips", server_type=server_type)
    page = visit(
        url.removesuffix("0") + "1",
        user_agent,
        5,
        viewport={"width": 390, "height": 844},
    )
    place = page.locator("[data-this-device]")

    expect(place.get_by_role("heading", name="On this device")).to_be_in_viewport()
    button = place.get_by_role("link", name="Get the app").bounding_box()
    # The bar with "Next" stays at the bottom of the screen.
    bar = page.locator("#wizard-next-btn").bounding_box()
    assert button
    assert bar
    assert button["y"] + button["height"] < bar["y"] - 12


def test_a_computer_without_an_external_address(guide, visit):
    page = visit(guide(STEP, external=None), WINDOWS)
    place = page.locator("[data-this-device]")

    expect(place.get_by_role("link")).to_have_count(1)
    expect(place.get_by_role("link")).to_have_text("Get the app")
    expect(place.get_by_role("link")).to_have_class(re.compile(r"\bbtn-primary\b"))
    assert "jellyfin.lan" not in page.content()


def test_a_chromebook_has_only_the_browser(guide, visit):
    page = visit(guide(STEP), CHROMEBOOK)
    place = page.locator("[data-this-device]")

    expect(place.get_by_role("link")).to_have_count(1)
    expect(place.get_by_role("link")).to_have_attribute("href", EXTERNAL)


@pytest.mark.parametrize(
    ("user_agent", "touch_points", "options"),
    [
        pytest.param("Something/1.0", 0, {}, id="unknown"),
        pytest.param(SAMSUNG_TV, 0, {}, id="tv"),
        pytest.param(FIRE_TABLET, 5, {}, id="fire-tablet"),
        pytest.param(LINUX, 5, {}, id="android-desktop-site"),
        pytest.param(IPHONE, 5, {"java_script_enabled": False}, id="no-javascript"),
    ],
)
def test_the_full_list_for_an_unknown_device(
    guide, visit, user_agent, touch_points, options
):
    page = visit(guide(STEP), user_agent, touch_points, **options)

    expect(page.locator("[data-this-device]")).to_be_hidden()
    assert _groups(page) == ["phone", "tv", "computer"]
    items = page.locator("[data-device]")
    expect(items).to_have_count(len(APP_LINKS["jellyfin"]))
    for item in items.all():
        expect(item).to_be_visible()
    assert page.errors == []


def test_the_block_after_next_and_no_request_to_another_server(guide, visit, app_url):
    url = guide("# Welcome", STEP)
    page = visit("about:blank", IPHONE, 5)
    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    page.goto(url)

    page.locator("#wizard-next-btn-desktop").click()

    expect(page.locator("[data-device-name]")).to_have_text("iPhone")
    assert len(requests) > 3
    assert not [r for r in requests if not r.startswith((app_url, "data:"))]


# ─── Slideshow ────────────────────────────────────────────────────────


def _slideshow(count: int) -> str:
    pictures = "\n".join(
        f'  url="{PICTURES}/{number}.svg" caption="Tip {number}"'
        for number in range(1, count + 1)
    )
    return f"{{{{ widget:slideshow\n{pictures}\n}}}}"


@pytest.fixture
def pictures(page: Page) -> list[str]:
    """The numbers of the pictures that the browser loaded."""
    loaded: list[str] = []

    def answer(route):
        loaded.append(route.request.url.removeprefix(PICTURES + "/"))
        route.fulfill(content_type="image/svg+xml", body=SVG)

    page.route(f"{PICTURES}/**", answer)
    page.set_viewport_size({"width": 390, "height": 844})
    return loaded


def _expect_picture(page: Page, number: int, total: int) -> None:
    expect(page.locator("[data-slide-position]")).to_have_text(f"{number} of {total}")
    expect(page.get_by_role("img", name=f"Tip {number}", exact=True)).to_be_in_viewport(
        ratio=0.9
    )


def test_the_buttons_and_the_keyboard(page: Page, guide, pictures):
    page.goto(guide(_slideshow(3)))
    previous = page.get_by_role("button", name="Previous picture")
    next_ = page.get_by_role("button", name="Next picture")

    _expect_picture(page, 1, 3)
    expect(previous).to_have_attribute("aria-disabled", "true")
    next_.click()
    _expect_picture(page, 2, 3)
    expect(previous).to_have_attribute("aria-disabled", "false")
    next_.click()
    _expect_picture(page, 3, 3)
    expect(next_).to_have_attribute("aria-disabled", "true")
    # The focus stays on the button, also at the end.
    expect(next_).to_be_focused()
    previous.click()
    _expect_picture(page, 2, 3)

    page.locator("[data-slides]").focus()
    page.keyboard.press("ArrowLeft")
    _expect_picture(page, 1, 3)
    page.keyboard.press("End")
    _expect_picture(page, 3, 3)
    page.keyboard.press("Home")
    _expect_picture(page, 1, 3)
    page.keyboard.press("ArrowRight")
    _expect_picture(page, 2, 3)


def test_two_fast_clicks_go_two_pictures(page: Page, guide, pictures):
    page.goto(guide(_slideshow(4)))

    page.get_by_role("button", name="Next picture").dblclick()

    _expect_picture(page, 3, 4)


def test_a_slow_browser_does_not_lose_a_click(page: Page, guide, pictures):
    page.goto(guide(_slideshow(4)))
    next_ = page.get_by_role("button", name="Next picture")
    expect(next_).to_be_visible()
    # The row starts to scroll, but the next frame comes much later.
    page.locator("[data-slides]").evaluate(
        """row => {
            row.scrollTo = ({ left }) => {
                row.dispatchEvent(new Event('scroll'));
                setTimeout(() => { row.scrollLeft = left; }, 400);
            };
        }"""
    )

    next_.click()
    page.wait_for_timeout(250)
    next_.click()

    _expect_picture(page, 3, 4)


def test_the_slideshow_does_not_move_by_itself(page: Page, guide, pictures):
    page.clock.install()
    page.goto(guide(_slideshow(3)))
    _expect_picture(page, 1, 3)
    page.locator("[data-slides]").evaluate(
        """row => {
            window.moves = 0;
            row.addEventListener('scroll', () => { window.moves += 1; });
        }"""
    )

    # All timers of one minute run now.
    page.clock.run_for(60_000)
    page.wait_for_timeout(300)

    assert page.evaluate("window.moves") == 0
    _expect_picture(page, 1, 3)


def test_many_pictures_load_only_when_the_guest_comes_near(page: Page, guide, pictures):
    page.goto(guide(_slideshow(20)), wait_until="networkidle")
    _expect_picture(page, 1, 20)

    assert "1.svg" in pictures
    assert len(pictures) < 10
    assert "20.svg" not in pictures

    page.locator("[data-slides]").focus()
    with page.expect_request(f"{PICTURES}/20.svg"):
        page.keyboard.press("End")
    _expect_picture(page, 20, 20)


def _swipe_left(page: Page, x: int, y: int) -> None:
    session = page.context.new_cdp_session(page)

    def touch(kind: str, *points: dict) -> None:
        session.send(
            "Input.dispatchTouchEvent", {"type": kind, "touchPoints": list(points)}
        )

    touch("touchStart", {"x": x, "y": y})
    for step in range(1, 16):
        touch("touchMove", {"x": x - 15 * step, "y": y})
    touch("touchEnd")


@pytest.mark.browser_context_args(has_touch=True)
def test_a_swipe_on_the_slideshow_stays_in_the_step(page: Page, guide, pictures):
    page.goto(guide(f"# First step\n\n{_slideshow(3)}", "# Second step"))
    _expect_picture(page, 1, 3)
    box = page.locator("[data-slides]").bounding_box()
    assert box

    _swipe_left(page, int(box["x"] + box["width"] - 40), int(box["y"] + 100))
    _expect_picture(page, 2, 3)
    page.wait_for_timeout(500)
    expect(page.get_by_role("heading", name="First step")).to_be_visible()

    # A swipe next to the slideshow still opens the next step.
    heading = page.get_by_role("heading", name="First step").bounding_box()
    assert heading
    _swipe_left(page, 330, int(heading["y"] + 10))
    expect(page.get_by_role("heading", name="Second step")).to_be_visible()


def test_the_next_step_waits_for_the_link_not_for_the_slideshow(
    page: Page, guide, pictures
):
    text = f"{_slideshow(2)}\n\n[My rules](#rules)"
    page.goto(guide(text, "# Second step", require_interaction=True))
    next_step = page.locator("#wizard-next-btn")
    expect(next_step).to_have_attribute("aria-disabled", "true")

    page.get_by_role("button", name="Next picture").click()
    _expect_picture(page, 2, 2)
    expect(next_step).to_have_attribute("aria-disabled", "true")

    page.get_by_role("link", name="My rules").click()
    expect(next_step).not_to_have_attribute("aria-disabled", "true")


def test_a_step_with_only_a_slideshow_does_not_block(page: Page, guide, pictures):
    page.goto(guide(_slideshow(2), "# Second step", require_interaction=True))

    page.locator("#wizard-next-btn").click()

    expect(page.get_by_role("heading", name="Second step")).to_be_visible()


def test_the_slideshow_without_javascript(browser, guide):
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    page.route(
        f"{PICTURES}/**",
        lambda route: route.fulfill(content_type="image/svg+xml", body=SVG),
    )
    page.goto(guide(_slideshow(3)))

    expect(page.get_by_role("img", name="Tip 1", exact=True)).to_be_visible()
    expect(page.locator("[data-slide-controls]")).to_be_hidden()
    assert page.locator("[data-slides]").evaluate(
        "row => row.scrollWidth > 2.5 * row.clientWidth"
        " && getComputedStyle(row).overflowX === 'auto'"
    )
    context.close()

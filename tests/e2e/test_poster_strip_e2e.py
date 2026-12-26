"""The poster strip (``widget:recently_added_media``) in the wizard.

The strip has the posters two times and slides by half of its track. The start
of the loop shows no jump only when half of the track is exactly one copy.

The posters come from a fake Jellyfin through the real image proxy. The app
runs in a thread of this process, on the database of the session app.
"""

import json
import threading
from collections import Counter
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect  # type: ignore
from werkzeug.serving import make_server

from app import create_app
from app.models import MediaServer, Settings, WizardBundle, WizardBundleStep, WizardStep
from app.services.wizard_widgets import WIDGET_REGISTRY
from tests.conftest import TestConfig
from tests.local_server import local_server

HTMX_ASSET = Path(__file__).resolve().parents[2] / "app/static/js/vendor/htmx.min.js"

pytestmark = pytest.mark.skipif(
    not HTMX_ASSET.exists(),
    reason="run npm --prefix app/static run build first",
)

DESKTOP = {"width": 1440, "height": 900}
PHONE = {"width": 390, "height": 844}
POSTER = '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="360"/>'

# The sizes of the strip, in CSS pixels. ``copy`` is the way from the first
# poster to the first poster of the second copy.
MEASURE = """() => {
  const strip = document.querySelector('.carousel-container');
  const track = strip.querySelector('.carousel-track');
  const items = [...track.children];
  const left = (el) => el.getBoundingClientRect().left;
  const image = items[0].firstElementChild.getBoundingClientRect();
  const item = items[0].getBoundingClientRect();
  return {
    strip: strip.clientWidth,
    height: strip.clientHeight,
    half: track.getBoundingClientRect().width / 2,
    copy: left(items[items.length / 2]) - left(items[0]),
    same: items.slice(0, items.length / 2).every((el, i) =>
      el.querySelector('img').src
        === items[i + items.length / 2].querySelector('img').src),
    gaps: [image.top - item.top, item.bottom - image.bottom, item.width - image.width],
    seconds: track.getAnimations()[0].effect.getTiming().duration / 1000 * 2
      / items.length,
  };
}"""
ALL_LOADED = """() => [...document.querySelectorAll('.carousel-item img')]
  .every((img) => img.complete && img.naturalWidth > 0)"""
# Where the posters in the strip are, with the loop at the start or the end.
IN_VIEW = """(progress) => {
  const strip = document.querySelector('.carousel-container');
  const track = strip.querySelector('.carousel-track');
  const [animation] = track.getAnimations();
  animation.pause();
  animation.currentTime = animation.effect.getTiming().duration * progress;
  const box = strip.getBoundingClientRect();
  return [...track.children]
    .map((el) => [el.getBoundingClientRect(), el.querySelector('img').src])
    .filter(([rect]) => rect.right > box.left && rect.left < box.right)
    .map(([rect, src]) => [Math.round((rect.left - box.left) * 10) / 10, src]);
}"""
# Just before the loop starts again. At 1, it is at the start already.
END = 1 - 1e-7


@pytest.fixture(scope="module")
def strip_app(app):
    """The URL of the app, and the number of requests for each image."""
    images = Counter()
    wizarr = create_app(TestConfig)  # type: ignore[arg-type]

    def counting(environ, start_response):
        if environ["PATH_INFO"] == "/image-proxy":
            images[f"/image-proxy?{environ['QUERY_STRING']}"] += 1
        return wizarr.wsgi_app(environ, start_response)

    server = make_server("127.0.0.1", 0, counting, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", images
    server.shutdown()


@pytest.fixture
def open_strip(page: Page, session, strip_app):
    """Open a public guide with a strip of *count* films."""
    base, images = strip_app
    films = []

    def jellyfin(_method, target, _headers, _body):
        if "/Images/" in target:
            return 200, {"Content-Type": "image/svg+xml"}, POSTER
        return 200, {"Content-Type": "application/json"}, json.dumps({"Items": films})

    def _open(count, *, viewport=DESKTOP, language="en", loaded=".carousel-item img"):
        films[:] = [
            {"Id": f"film-{n}", "Name": f"Film {n}", "ImageTags": {"Primary": "x"}}
            for n in range(count)
        ]
        images.clear()
        step = WizardStep(
            server_type="jellyfin",
            category="post_invite",
            position=1,
            markdown=f"# New\n\n{{{{ widget:recently_added_media limit={count} }}}}",
        )
        guide = WizardBundle(name="Strip", is_public=True)
        session.add_all(
            [step, guide, Settings(key="wizard_acl_enabled", value="false")]
        )
        session.flush()
        session.add(WizardBundleStep(bundle_id=guide.id, step_id=step.id, position=0))
        session.commit()
        page.set_viewport_size(viewport)
        page.goto(f"{base}/wizard/guide/{guide.id}/0?lang={language}")
        expect(page.locator(loaded).first).to_be_visible()
        page.wait_for_function(ALL_LOADED)
        return page

    with local_server(jellyfin) as url:
        session.add(
            MediaServer(name="Films", server_type="jellyfin", url=url, api_key="key")
        )
        session.commit()
        yield _open


@pytest.mark.parametrize("count", [1, 2, 12, 50])
def test_half_of_the_track_is_one_copy(open_strip, count):
    page = open_strip(count)

    for viewport in (DESKTOP, PHONE):
        page.set_viewport_size(viewport)
        sizes = page.evaluate(MEASURE)

        assert sizes["copy"] == pytest.approx(sizes["half"], abs=0.01)
        assert sizes["same"] is True
        assert sizes["copy"] > sizes["strip"]  # no empty part at the end
        assert sizes["height"] == 192
        assert sizes["gaps"] == [0, 0, 0]  # the posters are not cut
        assert sizes["seconds"] == 3
        assert page.evaluate(IN_VIEW, 0) == page.evaluate(IN_VIEW, END)


@pytest.mark.parametrize("count", [2, 50])
def test_each_poster_is_there_one_time(open_strip, strip_app, count):
    page = open_strip(count)

    titles = [f"Film {n}" for n in range(count)]
    images = page.locator(".media-carousel-widget").get_by_role("img")
    assert images.evaluate_all("(all) => all.map((img) => img.alt)") == titles

    sources = page.locator(".carousel-item img").evaluate_all(
        "(all) => all.map((img) => img.getAttribute('src'))"
    )
    assert len(set(sources)) == count
    assert {strip_app[1][source] for source in sources} == {1}


def test_the_strip_does_not_move_with_reduced_motion(open_strip, page: Page):
    page.emulate_media(reduced_motion="reduce")
    open_strip(12, viewport=PHONE)
    strip = page.locator(".carousel-container")

    assert strip.evaluate("(el) => el.getAnimations({subtree: true}).length") == 0
    assert strip.evaluate("(el) => getComputedStyle(el).maskImage") == "none"
    posters = strip.locator(".carousel-item:visible")
    expect(posters).to_have_count(12)

    # One stop for the keyboard. Then the arrow keys scroll.
    expect(posters.last).not_to_be_in_viewport()
    page.locator("#wizard-content").click(position={"x": 2, "y": 2})
    page.keyboard.press("Tab")
    expect(strip).to_be_focused()
    for _ in range(60):
        page.keyboard.press("ArrowRight")
    expect(posters.last).to_be_in_viewport(ratio=1)


def test_a_film_without_a_poster_has_an_icon_in_the_centre(open_strip, monkeypatch):
    monkeypatch.setattr(
        WIDGET_REGISTRY["recently_added_media"],
        "get_data",
        lambda *_args, **_kwargs: {"items": [{"title": "Film", "thumb": None}]},
    )
    page = open_strip(1, loaded=".carousel-item svg")

    offsets = page.locator(".carousel-item").first.evaluate(
        """(item) => {
          const box = item.getBoundingClientRect();
          const icon = item.querySelector('svg').getBoundingClientRect();
          return [icon.x + icon.width / 2 - box.x, icon.y + icon.height / 2 - box.y];
        }"""
    )
    assert offsets == pytest.approx([64, 96], abs=0.5)


def test_the_strip_has_no_empty_part_in_hebrew(open_strip):
    page = open_strip(6, language="he")

    assert page.evaluate("document.documentElement.dir") == "rtl"
    for progress in (0, 0.5, END):
        posters = page.evaluate(IN_VIEW, progress)
        strip = page.evaluate(MEASURE)["strip"]
        assert posters[0][0] <= 12  # the space between two posters
        assert posters[-1][0] + 128 >= strip - 12

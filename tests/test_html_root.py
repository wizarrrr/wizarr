"""The <html> root and the <head> of each layout (base.html, error pages)."""

from pathlib import Path

import pytest

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"
LAYOUTS = sorted(
    path for path in TEMPLATES.rglob("*.html") if "<html" in path.read_text()
)


def test_the_layouts_are_found():
    names = {path.relative_to(TEMPLATES).as_posix() for path in LAYOUTS}

    assert {"base.html", "error/404.html", "error/500.html"} <= names


@pytest.mark.parametrize("layout", LAYOUTS, ids=lambda path: path.name)
def test_viewport_allows_zoom(layout):
    # WCAG 1.4.4: people must be able to zoom the page on a phone.
    source = layout.read_text()

    assert 'name="viewport"' in source
    assert "user-scalable" not in source
    assert "maximum-scale" not in source


@pytest.mark.parametrize("layout", LAYOUTS, ids=lambda path: path.name)
def test_html_root_takes_lang_and_dir_from_the_locale(layout):
    assert '<html lang="{{ html_lang }}" dir="{{ html_dir }}">' in layout.read_text()


@pytest.mark.parametrize(
    ("requested", "root"),
    [
        ("en", '<html lang="en" dir="ltr">'),
        ("fr", '<html lang="fr" dir="ltr">'),
        ("pt_BR", '<html lang="pt-BR" dir="ltr">'),
        ("zh_Hans", '<html lang="zh-Hans" dir="ltr">'),
        ("he", '<html lang="he" dir="rtl">'),
        ("fa", '<html lang="fa" dir="rtl">'),
    ],
)
def test_page_root_follows_the_active_locale(client, session, requested, root):
    response = client.get(f"/wizard/help?lang={requested}")

    assert response.status_code == 200
    assert root in response.get_data(as_text=True)


def test_error_page_root_follows_the_active_locale(client, session):
    response = client.get("/no-such-page?lang=he")

    assert response.status_code == 404
    assert '<html lang="he" dir="rtl">' in response.get_data(as_text=True)

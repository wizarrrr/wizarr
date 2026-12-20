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

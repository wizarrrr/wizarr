#!/usr/bin/env python3
"""Render the PNG images of the emails from the logos and icons of the app.

Mail clients block SVG files, so the emails (app/templates/email) use PNG
files. Run this script again after a change of a server logo:

    uv run python scripts/render_email_images.py

To add a logo, add the server type to SERVERS and to the list in
app/templates/email/user_lifecycle.html.

The backgrounds are transparent tints, so that one file fits the light and the
dark card. The icon colours have a contrast of 3:1 or more on both.
"""

from base64 import b64encode
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import sync_playwright

APP = Path(__file__).resolve().parents[1] / "app"
LOGOS = APP / "static" / "img" / "svg-logos"
OUTPUT = APP / "static" / "img" / "email"

# Phones have up to 3 pixels for each CSS pixel.
SCALE = 3

# The round status icon of the public pages: 64 px, with a 32 px icon.
STATUS = {
    "activated": ("check", "#15924a", "rgb(34 197 94 / 0.14)"),
    "expired": ("clock", "#e5484d", "rgb(248 113 113 / 0.14)"),
    "deleted": ("x-mark", "#e5484d", "rgb(248 113 113 / 0.14)"),
}

# The logo tile of a server, server_logo() in public/macros.html: 48 px, with
# a 28 px logo on the colour of the server type at 15%.
SERVERS = {
    "plex": "rgb(229 160 13 / 0.15)",
    "jellyfin": "rgb(170 92 195 / 0.15)",
    "emby": "rgb(82 181 75 / 0.15)",
    "audiobookshelf": "rgb(205 157 73 / 0.15)",
}


def _tile(size: int, radius: str, background: str, content: str, color: str) -> str:
    return (
        f'<div id="image" style="width:{size}px;height:{size}px;'
        f"border-radius:{radius};background:{background};color:{color};"
        f'display:grid;place-items:center">{content}</div>'
    )


def _images() -> dict[str, str]:
    """Return the HTML of each image by its file name."""
    templates = Environment(loader=FileSystemLoader(APP / "templates"), autoescape=True)
    icon = templates.get_template("components/icon.html").module.icon  # type: ignore[attr-defined]

    images = {}
    for name, (icon_name, color, tint) in STATUS.items():
        images[f"status-{name}.png"] = _tile(
            64, "50%", tint, icon(icon_name, "icon-32"), color
        )
    for name, tint in SERVERS.items():
        logo = b64encode((LOGOS / f"{name}.svg").read_bytes()).decode()
        images[f"server-{name}.png"] = _tile(
            48,
            "12px",
            tint,
            f'<img class="icon-28" src="data:image/svg+xml;base64,{logo}">',
            "inherit",
        )
    # The server types without a logo.
    images["server-default.png"] = _tile(
        48,
        "12px",
        "rgb(133 142 160 / 0.18)",
        icon("server-stack", "icon-28"),
        "#747d90",
    )
    return images


def main() -> None:
    OUTPUT.mkdir(exist_ok=True)
    style = (
        "<style>body{margin:0}.icon-32{width:32px;height:32px}"
        ".icon-28{width:28px;height:28px}</style>"
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(device_scale_factor=SCALE)
        for filename, html in _images().items():
            page.set_content(style + html, wait_until="load")
            page.locator("#image").screenshot(
                path=OUTPUT / filename, omit_background=True
            )
            print(f"{filename}: {(OUTPUT / filename).stat().st_size} bytes")
        browser.close()


if __name__ == "__main__":
    main()

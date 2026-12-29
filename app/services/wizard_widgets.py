"""
Wizard widget system for embedding dynamic content in wizard steps.

Widgets are inserted into markdown content using special syntax:
{{ widget:recently_added_media }}
{{ widget:recently_added_media limit=6 }}
{{ widget:recently_added_media libraries="Movies, TV Shows" limit=12 }}
{{ widget:collection_media collection="My Collection" }}
{{ widget:collection_media collection="My Collection" limit=15 }}
{{ widget:button url="https://example.com" text="Click Here" }}
{{ widget:get_the_app }}
{{ widget:get_the_app server="jellyfin" }}
{{ widget:image url="https://example.com/picture.jpg" caption="What it shows" }}
{{ widget:slideshow
  url="https://example.com/1.jpg" caption="First picture"
  url="https://example.com/2.jpg" caption="Second picture"
}}

A wrong widget shows nothing to a guest. An admin sees a note (admin_note).

Cards use delimiter syntax:
|||
# Card Title
This is the card content with **markdown** support.
|||
"""

import logging
import re
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import markdown
from flask import render_template, render_template_string
from flask_babel import gettext as _
from flask_login import current_user
from markupsafe import Markup

from app.services.app_links import APP_LINKS, all_apps_url, device_groups
from app.services.media.service import get_media_client
from app.services.media.utils import enabled_library_names
from app.services.server_address import external_url_for_visitor
from app.services.wizard_templates import (
    plain_text,
    render_wizard_template,
    wizard_context,
)
from app.utils.urls import http_url

# The second part is for a call with a quote too few or too many: it ends at
# the first "}}". Without it, the call goes to Jinja and breaks the step.
WIDGET_PATTERN = re.compile(
    r"""\{\{\s*(widget:(?:(?:[^}"']|"[^"]*"|'[^']*')*|(?:(?!\{\{|\}\}).)*))\}\}""",
    re.DOTALL,
)
# key="value", key=_("translated value") or key=value
_ARGUMENT_PATTERN = re.compile(r'(\w+)=(?:"([^"]*)"|(\w+\([^)]+\))|(\S+))')


def admin_note(*texts: str) -> str:
    """Notes about a wrong block, for a signed-in admin. A guest gets nothing."""
    if not texts or not getattr(current_user, "is_authenticated", False):
        return ""
    return _as_block(render_template("wizard/widgets/admin_note.html", texts=texts))


def _as_block(html: str) -> str:
    """Put the HTML between empty lines, so that Markdown does not change it."""
    return f'\n\n<div class="widget-container">\n{html}\n</div>\n\n'


class WizardWidget:
    """Base class for wizard widgets."""

    def __init__(self, name: str, template: str):
        self.name = name
        self.template = template

    def render(self, server_type: str, _context: dict | None = None, **kwargs) -> str:
        """Render the widget with given parameters."""
        try:
            data = self.get_data(server_type, **kwargs)
            return _as_block(render_template_string(self.template, **data))
        except Exception:
            # Fail gracefully in wizard context
            logging.warning("Cannot render wizard widget %s.", self.name, exc_info=True)
            return admin_note(_("Wizarr cannot show this block now."))

    def get_data(self, _server_type: str, **_kwargs) -> dict[str, Any]:
        """Override this method to provide data for the widget."""
        return {}

    def arguments(self, pairs: list[tuple[str, str]]) -> dict[str, Any]:
        """The arguments for ``render`` from the call in the step."""
        arguments: dict[str, Any] = {}
        for key, value in pairs:
            arguments[key] = value
            with suppress(ValueError):
                arguments[key] = int(value)
        return arguments


class RecentlyAddedMediaWidget(WizardWidget):
    """Widget to show recently added media from the server."""

    def __init__(self):
        # The strip loops by holding the item list twice and sliding exactly
        # half its own width, so at the moment it resets the poster under every
        # pixel is the one that was already there. That only holds when the two
        # halves are identical in width, which is why the spacing is a right
        # margin on every item rather than a gap on the track: a flex gap is
        # drawn between items but not after the last one, so one half came out
        # a gap narrower than the other and the reset jumped. The CSS lives in
        # style.css.
        template = """
        {%- macro poster(item, is_repeat) -%}
        <div class="carousel-item"{% if is_repeat %} aria-hidden="true"{% endif %}>
            {% if item.thumb %}
            <img src="{{ item.thumb }}" alt="{{ item.title }}"
                 decoding="async"
                 class="w-full h-full object-cover rounded-lg shadow-lg hover:shadow-xl transition-shadow duration-300">
            {% else %}
            <div class="w-full h-full bg-gradient-to-br from-primary/20 to-primary/40 rounded-lg shadow-lg flex items-center justify-center">
                <svg class="w-8 h-8 text-primary" fill="currentColor" viewBox="0 0 20 20">
                    <path d="M4 3a2 2 0 00-2 2v10a2 2 0 002 2h12a2 2 0 002-2V5a2 2 0 00-2-2H4zm12 12H4l4-8 3 6 2-4 3 6z"/>
                </svg>
            </div>
            {% endif %}
        </div>
        {%- endmacro -%}
        {# not-prose: the widget is injected into markdown that renders inside
           .prose, whose img rule adds a ~2em vertical margin. That was harmless
           while the poster sized itself, but the item needs a fixed height for
           the two halves to match, and the margin pushed the poster down until
           the strip clipped its bottom. #}
        <div class="media-carousel-widget not-prose my-6">
            {% if items %}
            {# Every copy is 40 posters, repeating a short list and trimming the
               last repeat, so one copy (5600px) is always wider than the strip.
               Lists longer than 40 are kept whole. The loop is 3s per poster.
               A screen reader gets each poster one time: the repeats are
               aria-hidden, and "reduce motion" does not show them. #}
            {% set per_copy = 40 %}
            {% if items|length < per_copy %}
            {% set run = (items * ((per_copy / items|length)|round(0, 'ceil')|int))[:per_copy] %}
            {% else %}
            {% set run = items %}
            {% endif %}
            <div class="carousel-container">
                <div class="carousel-track animate-scroll" style="animation-duration: {{ run|length * 3 }}s">
                    {% for item in run %}{{ poster(item, loop.index > items|length) }}{% endfor %}
                    {# Second copy is what makes the reset invisible. #}
                    {% for item in run %}{{ poster(item, true) }}{% endfor %}
                </div>
            </div>

            {% else %}
            <div class="text-center py-8 text-fg-muted">
                <svg class="w-12 h-12 mx-auto mb-2 text-fg-muted" fill="currentColor" viewBox="0 0 20 20">
                    <path d="M4 3a2 2 0 00-2 2v10a2 2 0 002 2h12a2 2 0 002-2V5a2 2 0 00-2-2H4zm12 12H4l4-8 3 6 2-4 3 6z"/>
                </svg>
                <p class="text-sm">{{ _("No recent content available") }}</p>
            </div>
            {% endif %}
        </div>
        """
        super().__init__("recently_added_media", template)

    def get_data(self, _server_type: str, **_kwargs) -> dict[str, Any]:
        """Fetch recently added media from the server."""
        server_type = _server_type
        limit = _kwargs.get("limit", 6)

        try:
            # Get media client for the server type
            from app.models import MediaServer

            server = MediaServer.query.filter_by(server_type=server_type).first()

            if not server:
                # Try to get any server if none match the exact type
                server = MediaServer.query.first()

            if not server:
                return {"items": [], "limit": limit}

            client = get_media_client(server.server_type, server)

            if not client:
                return {"items": [], "limit": limit}

            library_names = widget_library_names(server, _kwargs.get("libraries"))
            recent_items = client.get_recent_items(
                limit=limit, library_names=library_names
            )

            return {"items": recent_items, "limit": limit}

        except Exception:
            # Return empty data on any error to fail gracefully
            return {"items": [], "limit": limit}


def widget_library_names(server, requested: object = None) -> set[str] | None:
    """Return the names of the libraries that a media widget can show.

    ``requested`` is the ``libraries`` argument: names with commas between
    them. Without it, the widget uses the libraries that are enabled in
    Wizarr for the server. ``None`` means that Wizarr has no library list for
    the server, so the widget can show all libraries.
    """
    if requested is not None and str(requested).strip():
        return {name.strip() for name in str(requested).split(",") if name.strip()}
    return enabled_library_names(server.id)


class CollectionMediaWidget(RecentlyAddedMediaWidget):
    """Show posters from a named Plex collection."""

    def __init__(self):
        # Reuse Wizarr's built-in carousel so upstream styling changes continue
        # to apply to this custom widget.
        super().__init__()
        self.name = "collection_media"

    def get_data(self, _server_type: str, **_kwargs) -> dict[str, Any]:
        collection_name = str(_kwargs.get("collection", "")).strip()
        try:
            limit = max(0, int(_kwargs.get("limit", 15)))
        except (TypeError, ValueError):
            limit = 15

        if not collection_name:
            return {"items": [], "limit": limit}

        try:
            from app.models import MediaServer

            server = MediaServer.query.filter_by(server_type=_server_type).first()
            if server is None:
                return {"items": [], "limit": limit}

            client = get_media_client(server.server_type, server)
            plex = getattr(client, "server", None)
            if plex is None or not hasattr(plex, "library"):
                return {"items": [], "limit": limit}

            wanted = collection_name.casefold()
            for section in plex.library.sections():
                for collection in section.collections():
                    if str(collection.title).casefold() != wanted:
                        continue

                    media_items = collection.items()
                    if limit:
                        media_items = media_items[:limit]

                    return {
                        "items": [
                            self._normalise_item(item, client) for item in media_items
                        ],
                        "limit": limit,
                    }
        except Exception as exc:
            logging.warning(
                "Unable to render Plex collection %r: %s", collection_name, exc
            )

        return {"items": [], "limit": limit}

    @staticmethod
    def _normalise_item(item, client) -> dict[str, str]:
        title = str(getattr(item, "title", ""))
        thumb_url = ""

        try:
            # PlexAPI's thumbUrl is already an absolute, authenticated URL.
            direct_url = getattr(item, "thumbUrl", "") or ""
            if direct_url:
                thumb_url = client.generate_image_proxy_url(direct_url)
        except Exception as exc:
            logging.debug("Failed to proxy artwork for %r: %s", title, exc)

        return {"title": title, "thumb": thumb_url}


class CardWidget(WizardWidget):
    """Widget to create a card - not used with standard widget syntax, rendered via delimiter."""

    def __init__(self):
        # Placeholder - cards are handled by process_card_delimiters
        super().__init__("card", "")

    def render(self, server_type: str, _context: dict | None = None, **kwargs) -> str:  # noqa: ARG002
        """Cards should use delimiter syntax instead."""
        return '\n\n<div class="text-sm text-yellow-500 italic">Use ||| delimiter syntax for cards instead</div>\n\n'


class ButtonWidget(WizardWidget):
    """Widget to create a standard Wizarr button with a link."""

    def __init__(self):
        # Empty template since we'll override render
        super().__init__("button", "")

    def render(self, server_type: str, _context: dict | None = None, **kwargs) -> str:  # noqa: ARG002
        """Render the button widget with direct HTML generation."""
        try:
            import html

            url = str(kwargs.get("url", ""))
            text = str(kwargs.get("text", "Click Here"))
            context = wizard_context(_context or kwargs.pop("context", {}) or {})

            # If URL is a Jinja variable name (no protocol and no slashes), try to resolve it from context
            if "{{" in url or "{%" in url:
                url = render_wizard_template(url, context)
            elif (
                url
                and not url.startswith(("http://", "https://", "//", "{{"))
                and "/" not in url
            ):
                # First try to get it from context directly
                if url in context:
                    url = context[url]
                else:
                    # Try to render it as a Jinja variable
                    try:
                        url = render_wizard_template(f"{{{{ {url} }}}}", context)
                    except Exception as exc:
                        # If rendering fails, keep original value
                        logging.debug(f"Failed to render URL template '{url}': {exc}")

            text = _render_text(text, context)

            url = str(url or "")
            # Reject executable URL schemes before creating an anchor.
            if any(ord(char) < 32 for char in url) or urlsplit(
                url
            ).scheme.lower() not in ("", "http", "https", "mailto"):
                return ""

            # Ensure URL has proper protocol if missing
            if (
                url
                and not urlsplit(url).scheme
                and not url.startswith(("/", "#"))
                and "." in url
            ):
                # If it looks like a domain, prepend https://
                url = f"https://{url}"

            # Validate required parameters after processing
            if not url:
                # Empty URL means server not configured - hide button gracefully
                return ""

            if not text:
                return admin_note(_("This button has no text."))

            # Escape for safety. The step is Markdown, and the text can be a
            # text of the invitation, which is not escaped here yet.
            escaped_text = plain_text(text)
            escaped_url = html.escape(url)

            # Generate button HTML
            return f'''
<div class="not-prose mt-6 mb-6 flex w-full justify-center">
<div class="inline-flex">
    <a href="{escaped_url}" class="btn btn-primary" style="text-decoration: none;" target="_blank" rel="noopener noreferrer">
        {escaped_text}
    </a>
</div>
</div>
'''

        except Exception:
            logging.debug("Cannot render wizard button.", exc_info=True)
            return admin_note(_("Wizarr cannot show this block now."))


def _render_text(text: str, context: dict) -> str:
    """Fill in a text of a widget: a ``_("...")`` call or template variables."""
    if text.startswith("_("):
        return render_wizard_template(f"{{{{ {text} }}}}", context)
    if "{{" in text or "{%" in text:
        return render_wizard_template(text, context)
    return text


class GetTheAppWidget(WizardWidget):
    """The official app for each device of the guest (app_links.py).

    js/pages/get-the-app.js puts the device of the guest first. The page has
    the full list, so it also works without JavaScript.
    """

    def __init__(self):
        super().__init__("get_the_app", "wizard/widgets/get_the_app.html")

    def render(self, server_type: str, _context: dict | None = None, **kwargs) -> str:
        server = self._server_of_step(_context or {})
        named = str(kwargs.get("server", "")).strip().lower()
        if named:
            server_type = named
        elif server_type == "custom" and server:
            # A step of a bundle: the server that the guest joins.
            server_type = server.server_type

        if server_type not in APP_LINKS:
            return admin_note(
                _("Wizarr has no list of apps for this type of media server.")
            )

        browser_url = None
        if server and server.server_type == server_type:
            browser_url = http_url(external_url_for_visitor(server))
        return _as_block(
            render_template(
                self.template,
                server_type=server_type,
                groups=device_groups(server_type),
                all_apps=all_apps_url(server_type),
                browser_url=browser_url,
            )
        )

    @staticmethod
    def _server_of_step(context: dict):
        """The server of the variables of the step, or None.

        ``external_url`` in the variables can be the internal address of a
        server without an external one. So do not show it: find the server.
        """
        from app.models import MediaServer

        for server in MediaServer.query.filter_by(name=context.get("server_name")):
            address = external_url_for_visitor(server) or server.url or ""
            if address == context.get("external_url"):
                return server
        return None


@dataclass(frozen=True)
class Picture:
    """A picture of a step. The texts are safe in HTML and in Markdown."""

    url: str
    caption: Markup
    alt: Markup


def _picture_url(address: str) -> str | None:
    """The address if it is a web address (http, https) of a picture, or None."""
    url = http_url(address)
    if not url or re.search(r'[\s"<>\\\x00-\x1f\x7f]', url):
        return None
    try:
        return url if urlsplit(url).hostname else None
    except ValueError:
        return None


def _picture(arguments: dict[str, str], context: dict, name: str) -> Picture | None:
    """Make a picture, or None if its address is wrong.

    ``name`` is the alt text of a picture that has no text.
    """
    url = _picture_url(arguments.get("url", ""))
    if url is None:
        return None

    def text(key: str) -> str:
        return " ".join(_render_text(arguments.get(key, ""), context).split())

    caption = text("caption")
    alt = text("alt") or caption or name
    return Picture(url, Markup(plain_text(caption)), Markup(plain_text(alt)))  # noqa: S704


def _picture_problems(
    arguments: dict[str, str], picture: Picture | None, name: str
) -> list[str]:
    """What the admin must change in this picture."""
    if picture is None:
        return [
            _(
                "%(picture)s: the address must start with http:// or https:// "
                "and have no spaces or quotes.",
                picture=name,
            )
        ]
    if not (arguments.get("caption") or arguments.get("alt")):
        return [
            _(
                "%(picture)s: write a caption or an alt text. "
                "Guests who cannot see the picture need it.",
                picture=name,
            )
        ]
    return []


class ImageWidget(WizardWidget):
    """One picture with a caption."""

    def __init__(self):
        super().__init__("image", "wizard/widgets/image.html")

    def arguments(self, pairs: list[tuple[str, str]]) -> dict[str, Any]:
        return {"picture": dict(pairs)}

    def render(self, server_type: str, _context: dict | None = None, **kwargs) -> str:  # noqa: ARG002
        arguments, name = kwargs["picture"], _("Image")
        picture = _picture(arguments, wizard_context(_context), name)
        html = ""
        if picture:
            html = _as_block(render_template(self.template, picture=picture))
        return html + admin_note(*_picture_problems(arguments, picture, name))


class SlideshowWidget(WizardWidget):
    """A list of pictures. The guest goes from one to the next.

    The pictures are a row that scrolls (CSS scroll-snap), so a swipe works
    without JavaScript. js/pages/slideshow.js adds the buttons and the keys.
    """

    def __init__(self):
        super().__init__("slideshow", "wizard/widgets/slideshow.html")

    def arguments(self, pairs: list[tuple[str, str]]) -> dict[str, Any]:
        """Each ``url`` starts a new picture."""
        pictures: list[dict[str, str]] = []
        for key, value in pairs:
            if key == "url" or not pictures:
                pictures.append({})
            pictures[-1][key] = value
        return {"pictures": pictures}

    def render(self, server_type: str, _context: dict | None = None, **kwargs) -> str:  # noqa: ARG002
        context = wizard_context(_context)
        pictures, problems = [], []
        for number, arguments in enumerate(kwargs["pictures"], start=1):
            name = _("Picture %(num)d", num=number)
            picture = _picture(arguments, context, name)
            problems += _picture_problems(arguments, picture, name)
            if picture:
                pictures.append(picture)
        if not kwargs["pictures"]:
            problems.append(_("This slideshow has no pictures."))

        html = ""
        if pictures:
            html = _as_block(render_template(self.template, pictures=pictures))
        return html + admin_note(*problems)


# Widget registry
WIDGET_REGISTRY = {
    "recently_added_media": RecentlyAddedMediaWidget(),
    "collection_media": CollectionMediaWidget(),
    "button": ButtonWidget(),
    "get_the_app": GetTheAppWidget(),
    "image": ImageWidget(),
    "slideshow": SlideshowWidget(),
}


def process_card_delimiters(content: str) -> str:
    """
    Process card delimiters (|||) and convert to styled cards.

    Example:
    |||
    # Card Title
    This is content
    |||
    """

    def replace_card(match):
        card_content = match.group(1).strip()

        if not card_content:
            return admin_note(_("This card has no content."))

        try:
            # Convert markdown to HTML
            html_content = markdown.markdown(
                card_content, extensions=["extra", "nl2br"]
            )

            # Wrap in card styling with extra bottom margin for spacing between cards
            # The step around the card has the prose styles and colours.
            return f"""<div class="card-widget mt-6 mb-8 rounded-card bg-surface-2 p-5 sm:p-6">
    <div>
        {html_content}
    </div>
</div>"""

        except Exception:
            logging.warning("Cannot render a card of a wizard step.", exc_info=True)
            return admin_note(_("Wizarr cannot show this block now."))

    # Match ||| ... ||| patterns
    pattern = r"\|\|\|\s*\n(.*?)\n\s*\|\|\|"
    return re.sub(pattern, replace_card, content, flags=re.DOTALL)


def _arguments(source: str) -> list[tuple[str, str]]:
    """Read ``key=value`` pairs in their order. A value can have quotes."""
    return [
        (
            match[1],
            next((value for value in match.groups()[1:] if value is not None), ""),
        )
        for match in _ARGUMENT_PATTERN.finditer(source)
    ]


def process_widget_placeholders(
    content: str, server_type: str, context: dict | None = None
) -> str:
    """
    Process widget placeholders in markdown content.

    The syntax is at the top of this file.
    """
    context = context or {}

    def replace_widget(match):
        # The name of the widget, then its arguments.
        parts = match[1][len("widget:") :].split(None, 1)
        name, source = (*parts, "", "")[:2]
        widget = WIDGET_REGISTRY.get(name)
        if widget is None:
            return admin_note(
                _('Wizarr does not know the block "%(name)s".', name=name)
            )
        try:
            arguments = widget.arguments(_arguments(source))
            return widget.render(server_type, _context=context, **arguments)
        except Exception:
            logging.warning("Cannot render wizard widget %s.", name, exc_info=True)
            return admin_note(_("Wizarr cannot show this block now."))

    # Match {{ widget:... }} patterns specifically (not other {{ }} expressions)
    return WIDGET_PATTERN.sub(replace_widget, content)

"""Each template request that changes state sends a CSRF token.

* A plain HTML form (``method="post"``, no ``hx-*``) needs a ``csrf_token``
  field: ``{{ csrf_token() }}`` or ``{{ form.hidden_tag() }}``. No form can
  post to an exempt route: the only exempt requests are API calls with an
  ``X-API-Key`` header, and an HTML form cannot send a header.
* An htmx request (``hx-post``, ``hx-put``, ``hx-patch``, ``hx-delete``,
  ``htmx.ajax``) and a ``fetch()`` call get the token as the ``X-CSRFToken``
  header from ``static/js/request-guard.js``. ``base.html`` loads that
  script, so the template must extend ``base.html``, or be a fragment that
  htmx loads into such a page (no ``<html>`` of its own).

The test renders each template that has such a request and also checks the
source: a render does not show the forms in a loop over an empty list.
"""

import re

import pytest
from flask import url_for
from flask_wtf.csrf import generate_csrf, validate_csrf
from jinja2 import ChainableUndefined
from markupsafe import Markup

from app import create_app
from tests.conftest import TestConfig

# An attribute, or a key of the attrs dict of a component macro
# ({"hx-post": url}).
MUTATING_HTMX = re.compile(
    r"\bhx-(post|put|patch|delete)\s*=|[\"']hx-(post|put|patch|delete)[\"']\s*:", re.I
)
MUTATING_JS = re.compile(
    r"htmx\.ajax\(\s*['\"](POST|PUT|PATCH|DELETE)|method:\s*['\"](POST|PUT|PATCH|DELETE)",
    re.I,
)
TOKEN_IN_SOURCE = re.compile(r"csrf_token\(\)|hidden_tag\(\)")
TOKEN_INPUT = re.compile(
    r'<input\b(?=[^>]*\bname="csrf_token")(?=[^>]*\btype="hidden")[^>]*'
    r'\bvalue="([^"]+)"',
    re.I,
)


class CsrfConfig(TestConfig):
    WTF_CSRF_ENABLED = True


@pytest.fixture(scope="module")
def csrf_app(app):
    return create_app(CsrfConfig)  # type: ignore[arg-type]


def _tag_end(source: str, start: int) -> int:
    """Index of the ">" that closes the tag at *start*, skipping Jinja and quotes."""
    i, quote = start, None
    while i < len(source):
        if quote is None and source.startswith(("{{", "{%", "{#"), i):
            close = {"{{": "}}", "{%": "%}", "{#": "#}"}[source[i : i + 2]]
            i = source.index(close, i) + 2
            continue
        char = source[i]
        if quote:
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == ">":
            return i
        i += 1
    raise ValueError("unclosed tag")


def _forms(source: str):
    """Yield (opening tag, body, line) for each <form> in *source*."""
    for match in re.finditer(r"<form\b", source, re.I):
        end = _tag_end(source, match.start())
        close = source.lower().find("</form>", end)
        body = source[end + 1 : close if close != -1 else len(source)]
        line = source.count("\n", 0, match.start()) + 1
        yield source[match.start() : end + 1], body, line


def _is_plain_post(tag: str) -> bool:
    method = re.search(r"\bmethod\s*=\s*[\"']?(\w+)", tag, re.I)
    is_post = bool(method) and method.group(1).lower() == "post"
    return is_post and not MUTATING_HTMX.search(tag)


def _templates(csrf_app):
    env = csrf_app.jinja_env
    for name in sorted(env.list_templates(extensions=["html"])):
        source = env.loader.get_source(env, name)[0]
        has_plain_post = any(_is_plain_post(tag) for tag, _, _ in _forms(source))
        uses_header = bool(MUTATING_HTMX.search(source) or MUTATING_JS.search(source))
        if has_plain_post or uses_header:
            yield name, source, has_plain_post, uses_header


def test_the_scan_finds_the_templates(csrf_app):
    names = {name for name, *_ in _templates(csrf_app)}
    # Plain forms, htmx forms, fetch() callers and blueprint templates.
    for expected in (
        "login.html",
        "invite.html",
        "choose-password.html",
        "setup/admin_account.html",
        "profile.html",
        "settings/passkeys/admin_passkeys.html",
        "activity/settings_tab.html",
    ):
        assert expected in names
    assert len(names) > 40


def test_each_plain_post_form_has_a_token_field(csrf_app):
    missing = []
    for name, source, has_plain_post, _ in _templates(csrf_app):
        if not has_plain_post:
            continue
        for tag, body, line in _forms(source):
            if _is_plain_post(tag) and not TOKEN_IN_SOURCE.search(body):
                missing.append(f"{name}:{line}")
    assert not missing, f"POST forms without a csrf_token field: {missing}"


def test_each_htmx_or_fetch_caller_loads_request_guard(csrf_app):
    standalone = []
    for name, source, _, uses_header in _templates(csrf_app):
        if not uses_header:
            continue
        extends_base = re.search(r"{%\s*extends\s+[\"']base\.html[\"']", source)
        own_page = re.search(r"<html\b", source, re.I) and name != "base.html"
        if own_page and not extends_base:
            standalone.append(name)
    assert not standalone, f"full pages without base.html send no token: {standalone}"


def test_base_layout_exposes_the_token_and_loads_request_guard(csrf_app, session):
    html = csrf_app.test_client().get("/login").get_data(as_text=True)

    meta = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
    assert meta
    assert "js/request-guard.js" in html
    # The login form sends the same token (test_csrf_protection.py posts it).
    assert TOKEN_INPUT.search(html).group(1) == meta.group(1)


# ── Render each template ────────────────────────────────────────────────────


class _Lenient(ChainableUndefined):
    """Any missing variable: renders as "", can be called and chained."""

    def __call__(self, *args, **kwargs):
        return self


class _FormStub:
    """Stands in for each FlaskForm: hidden_tag() gives the real token."""

    def hidden_tag(self, *args, **kwargs):
        return Markup(
            '<input id="csrf_token" name="csrf_token" type="hidden" value="{}">'
        ).format(generate_csrf())

    def __getattr__(self, name):
        return _Lenient(name=name)


def _lenient_url_for(endpoint, **values):
    try:
        return url_for(endpoint, **values)
    except Exception:
        return "/unbuildable"


def _render(csrf_app, name):
    env = csrf_app.jinja_env.overlay(undefined=_Lenient)
    context = {"form": _FormStub(), "url_for": _lenient_url_for}
    csrf_app.update_template_context(context)
    return env.get_template(name).render(context)


def test_each_rendered_post_form_carries_a_valid_token(csrf_app, session):
    failed = []
    for name, _, has_plain_post, _ in _templates(csrf_app):
        with csrf_app.test_request_context("/"):
            try:
                html = _render(csrf_app, name)
            except Exception as exc:
                failed.append(f"{name}: {type(exc).__name__}: {exc}")
                continue

            for tag, body, line in _forms(html):
                if not _is_plain_post(tag):
                    continue
                token = TOKEN_INPUT.search(body)
                assert token, f"{name}: rendered POST form at line {line} has no token"
                validate_csrf(token.group(1))

            if "<html" in html and has_plain_post:
                assert 'name="csrf-token"' in html, name

    # A template that does not render escapes the check above.
    assert not failed, f"templates that did not render: {failed}"


# ─── fetch() POST calls of the page modules ─────────────────────────────────
# js/request-guard.js adds the CSRF token to each state-changing fetch() to
# this site. The page modules (app/static/js/pages) must post to this site
# only: a path, a URL from a data-* attribute of the template, or a URL that
# this site sent back. The only other origin is plex.tv (the Plex sign-in),
# which must not get the token.

from pathlib import Path  # noqa: E402

PAGES_JS = Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "pages"
SAME_SITE_URL = re.compile(
    r"""^(?:['"`]/|[\w.]*dataset\.\w+|texts\.\w+|result\.redirect$)"""
)
FETCH = re.compile(r"\bfetch\(\s*([^,)]+)")


def _fetch_calls():
    for module in sorted(PAGES_JS.glob("*.js")):
        source = module.read_text(encoding="utf-8")
        for match in FETCH.finditer(source):
            options = source[match.end() : match.end() + 400].split("})", 1)[0]
            method = re.search(r"method:\s*['\"](\w+)['\"]", options)
            yield (
                module.name,
                match.group(1).strip(),
                (method.group(1).upper() if method else "GET"),
            )


def test_page_modules_post_only_to_this_site():
    calls = list(_fetch_calls())
    posts = [call for call in calls if call[2] != "GET"]

    assert posts, "the page modules have fetch() POST calls to check"
    for module, url, _method in posts:
        if url.startswith(("'https://plex.tv", '"https://plex.tv', "`https://plex.tv")):
            continue
        assert SAME_SITE_URL.match(url), f"{module}: fetch({url}) posts elsewhere"


def test_request_guard_loads_before_the_page_modules(client):
    body = client.get("/login").get_data(as_text=True)

    guard = body.index("js/request-guard.js")
    assert guard < body.index("</head>")
    for script in re.findall(r'src="([^"]*/js/pages/[^"]+)"', body):
        assert body.index(script) > guard

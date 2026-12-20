"""The component macros of app/templates/components/ and their demo page."""

import re

import pytest
from flask import render_template_string

DEMO = "/admin/_components"

IMPORTS = """
{% from "components/badge.html" import invite_status %}
{% from "components/button.html" import icon_button %}
{% from "components/form.html" import field, form, toggle %}
"""


def _render(app, source: str, **context) -> str:
    with app.test_request_context("/"):
        return render_template_string(IMPORTS + source, **context)


@pytest.mark.parametrize("path", [DEMO, f"{DEMO}/dialog"])
def test_demo_page_needs_an_admin_session(client, path):
    response = client.get(path)

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_demo_page_shows_every_macro_in_both_themes(admin_client):
    html = admin_client.get(DEMO).get_data(as_text=True)

    for marker in (
        'data-theme-scope="light"',
        'data-theme-scope="dark"',
        "btn btn-primary",
        "btn btn-icon",
        'name="csrf_token"',
        'role="switch"',
        'class="checkbox"',
        "<select",
        "<textarea",
        'data-invite-status="unlimited"',
        'class="data-table"',
        "data-table-empty",
        'role="alert"',
        "<dialog",
        'x-data="disclosure"',
        "x-data=\"tabs('one')\"",
        'x-data="copyText"',
        'x-data="confirm"',
        "js/pages/components-demo.js",
    ):
        assert marker in html, marker
    # Each scope has its own IDs.
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids))


def test_demo_dialog_is_a_fragment(admin_client):
    html = admin_client.get(f"{DEMO}/dialog").get_data(as_text=True)

    assert "data-demo-loaded" in html
    assert "<html" not in html


@pytest.mark.parametrize(("method", "has_token"), [("post", True), ("get", False)])
def test_form_macro_adds_the_token_to_post_forms(app, method, has_token):
    html = _render(
        app, '{% call form("/x", method=method) %}{% endcall %}', method=method
    )

    assert ('name="csrf_token"' in html) is has_token


def test_field_links_its_help_and_error(app):
    html = _render(
        app,
        '{{ field("email", "Email", type="email", help="Help", error="Bad", autocomplete="email") }}',
    )

    assert 'for="field-email"' in html
    assert 'aria-describedby="field-email-help field-email-error"' in html
    assert 'aria-invalid="true"' in html
    assert 'autocomplete="email"' in html
    assert 'id="field-email-error"' in html


def test_password_field_has_the_show_button(app):
    html = _render(app, '{{ field("password", "Password", type="password") }}')

    assert 'data-password-toggle aria-controls="field-password"' in re.sub(
        r"\s+", " ", html
    )


def test_icon_button_and_switch_have_names(app):
    html = _render(
        app, '{{ icon_button("Delete", "trash") }}{{ toggle("tv", "Live TV") }}'
    )

    assert 'aria-label="Delete"' in html
    assert 'role="switch"' in html
    assert 'for="field-tv"' in html


@pytest.mark.parametrize(
    ("status", "label", "tone"),
    [
        ("active", "Active", "bg-success-soft"),
        ("used", "Used", "bg-surface-3"),
        ("expired", "Expired", "bg-danger-soft"),
        ("unlimited", "Unlimited", "bg-accent-soft"),
    ],
)
def test_invite_status_badge(app, status, label, tone):
    html = _render(app, "{{ invite_status(status) }}", status=status)

    assert f'data-invite-status="{status}"' in html
    assert label in html
    assert tone in html


def test_confirm_dialog_of_each_page_has_no_form(app):
    # base.html renders it on every page, and some pages must have no form.
    with app.test_request_context("/"):
        html = render_template_string(
            '{% from "components/modal.html" import confirm_dialog %}{{ confirm_dialog() }}'
        )

    assert 'id="ui-confirm"' in html
    assert "<form" not in html
    assert html.count("data-dialog-close") == 2


def test_direct_load_of_api_keys_opens_the_settings_page(admin_client):
    # Without htmx the fragment had no styles; it is a full page now, with
    # the API Keys entry loading first.
    body = admin_client.get("/settings/api-keys").get_data(as_text=True)

    assert "<html" in body
    assert "x-data=\"tabs('api-keys')\"" in body
    api_keys_entry = body.split('hx-get="/settings/api-keys"', 1)[1].split(">", 1)[0]
    assert 'hx-trigger="load,click"' in api_keys_entry


def test_htmx_load_of_api_keys_is_still_a_fragment(admin_client):
    body = admin_client.get(
        "/settings/api-keys", headers={"HX-Request": "true"}
    ).get_data(as_text=True)

    assert "<html" not in body

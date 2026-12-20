"""Security headers on every response (app/security/headers.py)."""

import pytest
from flask import Response

from app.security.headers import DEFAULT_HEADERS


@pytest.mark.parametrize(
    "path", ["/login", "/static/js/request-guard.js", "/does-not-exist"]
)
def test_default_headers_on_pages_static_files_and_errors(client, path):
    response = client.get(path)

    for name, value in DEFAULT_HEADERS.items():
        assert response.headers.get(name) == value


def test_no_frame_header_so_dashboards_can_embed_wizarr(client):
    response = client.get("/login")

    assert "X-Frame-Options" not in response.headers
    assert "frame-ancestors" not in response.headers.get("Content-Security-Policy", "")


def test_view_can_set_its_own_referrer_policy(app):
    with app.test_request_context("/"):
        response = app.process_response(
            Response("ok", headers={"Referrer-Policy": "no-referrer"})
        )

    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["X-Content-Type-Options"] == "nosniff"

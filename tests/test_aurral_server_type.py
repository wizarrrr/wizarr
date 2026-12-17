"""Aurral is a full server type: forms, picker, expiry, connection check, create route.

All HTTP calls go to fakes. No test uses the network.
"""

from unittest.mock import patch

import pytest

from app.forms.settings import SettingsForm
from app.forms.wizard import WizardPresetForm, WizardStepForm
from app.models import MediaServer
from app.services.expiry import get_server_disable_capabilities
from app.services.media.client_base import CLIENTS
from app.services.media.service import check_server_connection, server_type_choices


class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload
        self.text = "json"

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class _Session:
    """Fake HTTP session that answers like an Aurral server."""

    def __init__(self, admin_key="good-key"):
        self.admin_key = admin_key
        self.calls = []

    def request(self, method, url, headers=None, **_kwargs):
        self.calls.append((method, url))
        if url.endswith("/api/health/live"):
            return _Resp(200, {"status": "ok"})
        if url.endswith("/api/users"):
            if (headers or {}).get("x-api-key") != self.admin_key:
                return _Resp(401, {"error": "Unauthorized"})
            return _Resp(200, [])
        raise AssertionError(f"Unexpected call: {method} {url}")


@pytest.fixture
def fake_aurral():
    session = _Session()
    with patch("app.services.media.client_base.get_http_session", return_value=session):
        yield session


@pytest.mark.parametrize("form_cls", [SettingsForm, WizardStepForm, WizardPresetForm])
def test_forms_accept_the_aurral_type(app, form_cls):
    with app.test_request_context():
        choices = [value for value, _label in form_cls().server_type.choices]
    assert "aurral" in choices


def test_aurral_is_registered_and_listed_in_the_picker():
    assert "aurral" in CLIENTS
    assert ("aurral", "Aurral") in server_type_choices()


def test_expiry_can_disable_aurral_users():
    assert get_server_disable_capabilities()["aurral"] is True


def test_connection_check_passes_with_the_admin_key(fake_aurral):
    ok, message = check_server_connection("aurral", "http://aurral.local/", "good-key")

    assert ok is True, message
    assert [url for _m, url in fake_aurral.calls] == [
        "http://aurral.local/api/health/live",
        "http://aurral.local/api/users",
    ]


def test_connection_check_refuses_a_bad_key(fake_aurral):
    ok, message = check_server_connection("aurral", "http://aurral.local", "bad-key")

    assert ok is False
    assert message


def test_create_route_adds_an_aurral_server(admin_client, fake_aurral, app):
    with patch("app.blueprints.media_servers.routes.list_users_for_server"):
        admin_client.post(
            "/settings/servers/create",
            data={
                "server_name": "Music",
                "server_type": "aurral",
                "server_url": "http://aurral.local",
                "api_key": "good-key",
            },
        )

    with app.app_context():
        server = MediaServer.query.filter_by(server_type="aurral").one()
        assert server.name == "Music"
        assert server.api_key == "good-key"


def test_create_route_refuses_a_bad_key_and_adds_nothing(
    admin_client, fake_aurral, app
):
    admin_client.post(
        "/settings/servers/create",
        data={
            "server_name": "Music",
            "server_type": "aurral",
            "server_url": "http://aurral.local",
            "api_key": "bad-key",
        },
    )

    with app.app_context():
        assert MediaServer.query.filter_by(server_type="aurral").count() == 0


def test_join_blueprint_is_registered(app):
    rules = {rule.rule for rule in app.url_map.iter_rules()}
    assert "/aurral/join" in rules

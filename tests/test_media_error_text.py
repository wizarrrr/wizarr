"""Error texts and log lines of the media clients show no URL credentials.

The media clients send some credentials in the query of the request URL
(the Subsonic u, t and s of Navidrome, the apiKey of Kavita). The text of a
requests or urllib3 exception contains that URL. The error messages and log
lines show each URL without its user info, query and fragment.
"""

import io
import logging
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import MaxRetryError, NewConnectionError
from urllib3.response import HTTPResponse

from app.models import MediaServer
from app.services import outbound
from app.services.media.kavita import KavitaClient
from app.services.media.navidrome import NavidromeClient
from app.services.servers import check_navidrome

SECRET = "SecretValue42"
ND = "http://navidrome.lan:4533"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            f"401 Client Error: Unauthorized for url: {ND}/rest/ping?u=a&t={SECRET}",
            f"401 Client Error: Unauthorized for url: {ND}/rest/ping",
        ),
        (
            f"Max retries exceeded with url: /rest/ping?u=a&t={SECRET}&s=x "
            "(Caused by NewConnectionError('refused'))",
            "Max retries exceeded with url: /rest/ping "
            "(Caused by NewConnectionError('refused'))",
        ),
        (
            f"see http://admin:{SECRET}@komga.lan/api#t={SECRET}",
            "see http://komga.lan/api",
        ),
        ("no address here", "no address here"),
        (f"{ND}/rest/ping;t={SECRET}", f"{ND}/rest/ping"),
    ],
)
def test_redact_urls(text, expected):
    assert outbound.redact_urls(text) == expected


def test_redact_exception_also_changes_the_chained_exceptions():
    try:
        try:
            raise MaxRetryError(None, f"/rest/ping?t={SECRET}", reason=None)  # type: ignore[arg-type]
        except MaxRetryError as inner:
            raise requests.ConnectionError(inner) from inner
    except requests.ConnectionError as exc:
        outbound.redact_exception(exc)
        assert SECRET not in str(exc)
        assert SECRET not in str(exc.__cause__)


def test_error_of_a_guarded_response_has_no_query():
    adapter = outbound._GuardedAdapter()
    request = requests.Request("GET", f"{ND}/rest/ping", params={"t": SECRET}).prepare()
    raw = HTTPResponse(body=io.BytesIO(b""), status=401, preload_content=False)

    response = adapter.build_response(request, raw)

    with pytest.raises(requests.HTTPError) as error:
        response.raise_for_status()
    assert SECRET not in str(error.value)
    assert response.url == request.url  # the response itself does not change


@pytest.fixture
def navidrome(session, clear_media_caches):
    server = MediaServer(
        name="nd", server_type="navidrome", url=ND, api_key="admin-password"
    )
    session.add(server)
    session.commit()
    return NavidromeClient(media_server=server)


def _reply(status):
    def send(self, request, **_kwargs):
        response = requests.Response()
        response.status_code = status
        response.url = request.url
        response.request = request
        response.raw = io.BytesIO(b"")
        return response

    return send


def _refuse(self, request, **_kwargs):
    reason = NewConnectionError(None, "Connection refused")  # type: ignore[arg-type]
    path = urlsplit(request.url)
    raise requests.ConnectionError(
        MaxRetryError(None, f"{path.path}?{path.query}", reason=reason),  # type: ignore[arg-type]
        request=request,
    )


def _sent_query(monkeypatch, send) -> dict:
    """Patch the transport and return the query of the request it gets."""
    sent = {}

    def recording_send(self, request, **kwargs):
        sent.update(parse_qsl(urlsplit(request.url).query))
        return send(self, request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", recording_send)
    return sent


def _secrets_in(caplog, message, values) -> list[str]:
    texts = [record.getMessage() for record in caplog.records] + [message]
    return [value for value in values if any(value in text for text in texts)]


@pytest.mark.parametrize("send", [_reply(401), _refuse], ids=["401", "refused"])
def test_navidrome_error_text_has_no_subsonic_auth(
    navidrome, caplog, monkeypatch, send
):
    sent = _sent_query(monkeypatch, send)

    with caplog.at_level(logging.INFO):
        ok, message = navidrome.validate_connection()

    assert ok is False
    assert message.startswith("Connection failed")
    assert _secrets_in(caplog, message, [sent["t"], sent["s"]]) == []


@pytest.mark.parametrize("send", [_reply(401), _refuse], ids=["401", "refused"])
def test_navidrome_connection_check_has_no_subsonic_auth(
    session, caplog, monkeypatch, send
):
    sent = _sent_query(monkeypatch, send)

    with caplog.at_level(logging.INFO):
        ok, message = check_navidrome(ND, "admin-password")

    assert ok is False
    assert _secrets_in(caplog, message, [sent["t"], sent["s"]]) == []


def test_kavita_error_text_has_no_api_key(session, caplog, monkeypatch):
    _sent_query(monkeypatch, _refuse)

    with caplog.at_level(logging.INFO):
        ok, message = KavitaClient.check_connection("http://kavita.lan", SECRET)

    assert ok is False
    assert _secrets_in(caplog, message, [SECRET]) == []

"""A server address with https:// that gives no secure connection (#1617).

The certificate of a Plex server is valid only for its plex.direct name, so
https:// with the LAN address fails. The admin saw only "Could not connect".

Each test makes a real connection to a small server on 127.0.0.1.
"""

import html
import re
import socket
import socketserver
import threading

import pytest

from app.services.media.service import CLIENTS
from app.services.servers import check_jellyfin, check_plex
from tests.fake_smtp import self_signed_context
from tests.local_server import local_server

CERTIFICATE = (
    "Wizarr does not trust the certificate of the {} server at this address. "
    "On your own network, use http:// instead of https://. Otherwise use the "
    "name that is in the certificate. The certificate must not be expired or "
    "self-signed."
)
NO_TLS = (
    "The {} server did not accept a secure connection at this address. If the "
    "server uses plain HTTP, use http:// instead of https://."
)
NOT_REACHED = (
    "Could not connect to the {} server. Please check if the server is running "
    "and the URL is correct."
)
PLEX_NAME = "192-168-1-10.0123456789abcdef.plex.direct"

pytestmark = pytest.mark.usefixtures("app_context")


@pytest.fixture
def app_context(app):
    with app.test_request_context():
        yield


@pytest.fixture(
    params=[(check_plex, "Plex"), (check_jellyfin, "Jellyfin")],
    ids=["plex", "jellyfin"],
)
def check(request):
    return request.param


@pytest.fixture
def trust(monkeypatch, tmp_path):
    """Trust the certificate of the test, as a real authority is trusted."""
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / "mail.pem"))


def _media_server(tls):
    return local_server(
        lambda *_: (200, {}, '<MediaContainer friendlyName="Den"/>'), tls
    )


def _log_line(caplog, name):
    lines = [record.getMessage() for record in caplog.records]
    (line,) = [line for line in lines if line.startswith(f"{name} connection error: ")]
    return line


@pytest.mark.usefixtures("trust")
def test_a_trusted_certificate_for_the_address_is_accepted(check, tmp_path):
    """So the tests below fail for the reason in their name."""
    run, _name = check
    with _media_server(self_signed_context(tmp_path)) as url:
        assert run(url, "key") == (True, "")


@pytest.mark.usefixtures("trust")
@pytest.mark.parametrize(
    ("certificate", "reason"),
    [
        ({"host_name": PLEX_NAME}, "IP address mismatch"),
        ({"expired": True}, "certificate has expired"),
    ],
    ids=["another name", "expired"],
)
def test_a_certificate_that_does_not_pass(check, tmp_path, caplog, certificate, reason):
    run, name = check
    with _media_server(self_signed_context(tmp_path, **certificate)) as url:
        assert run(url, "key") == (False, CERTIFICATE.format(name))
    assert reason in _log_line(caplog, name)


def test_a_self_signed_certificate(check, tmp_path, caplog):
    run, name = check
    with _media_server(self_signed_context(tmp_path)) as url:
        assert run(url, "key") == (False, CERTIFICATE.format(name))
    assert "self-signed certificate" in _log_line(caplog, name)


@pytest.mark.parametrize(
    "answer", [b"HTTP/1.1 400 Bad Request\r\n\r\n", b""], ids=["400", "close"]
)
def test_https_to_a_plain_http_port(check, caplog, answer):
    class PlainHTTP(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.recv(65536)
            self.request.sendall(answer)

    run, name = check
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), PlainHTTP) as server:
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        result = run(f"https://127.0.0.1:{server.server_address[1]}", "key")
        server.shutdown()

    assert result == (False, NO_TLS.format(name))
    assert "SSL" in _log_line(caplog, name)


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_a_refused_connection_keeps_its_text(check, caplog, scheme):
    run, name = check
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]

    assert run(f"{scheme}://127.0.0.1:{port}", "key") == (
        False,
        NOT_REACHED.format(name),
    )
    assert "refused" in _log_line(caplog, name)


def test_the_add_server_form_has_an_example_for_each_type(admin_client):
    page = admin_client.get("/settings/servers/create").get_data(as_text=True)
    field = re.search(r'<input type="text"\s+id="server_url".*?>', page, re.S)
    assert field
    tag = html.unescape(field.group())

    assert 'placeholder="http://192.168.1.10:32400"' in tag
    for server_type in CLIENTS:
        assert f'"{server_type}": "http://192.168.1.10:' in tag

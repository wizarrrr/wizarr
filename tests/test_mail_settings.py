"""Settings > Mailing: the mail server of the admin, and the test email."""

import json
import logging
import re
import socket
import threading
import time
from email.message import EmailMessage
from types import SimpleNamespace

import pytest

from app import config, create_app
from app.extensions import db
from app.models import Settings
from app.services import email as guest_email
from app.services.smtp import Mailer, MailError, MailServer
from tests.conftest import TestConfig
from tests.fake_smtp import fake_smtp, html_of, self_signed_context, text_of

SMTP_PASSWORD = "mail & server <password>"  # test fixture, not a real credential
HTMX = {"HX-Request": "true"}


@pytest.fixture
def mail():
    with fake_smtp() as server:
        yield server


@pytest.fixture(autouse=True)
def secrets_file(monkeypatch, tmp_path):
    """The tests read and write a secrets file of their own."""
    file = tmp_path / "secrets.json"
    file.write_text(json.dumps({"SECRET_KEY": "stays"}))
    monkeypatch.setattr(config, "SECRETS_FILE", file)
    return file


def form(mail=None, **changes):
    values = {
        "smtp_enabled": "1",
        "smtp_host": "127.0.0.1",
        "smtp_port": str(mail.port) if mail else "587",
        "smtp_username": "",
        "smtp_password": "",
        "smtp_from_address": "wizarr@example.com",
        "smtp_from_name": "Northside",
        "smtp_language": "en",
        **changes,
    }
    return {name: value for name, value in values.items() if value is not None}


def save(admin_client, mail=None, **changes) -> str:
    response = admin_client.post(
        "/settings/mailing", data=form(mail, **changes), headers=HTMX
    )
    assert response.status_code == 200
    return response.get_data(as_text=True)


def send_test(admin_client, mail=None, to="admin@example.com", **changes) -> str:
    response = admin_client.post(
        "/settings/mailing/test",
        data=form(mail, test_address=to, **changes),
        headers=HTMX,
    )
    assert response.status_code == 200
    return response.get_data(as_text=True)


def stored() -> dict[str, str | None]:
    return {row.key: row.value for row in Settings.query}


# ─── The password ────────────────────────────────────────────────────────


def test_the_password_is_encrypted_in_the_database(admin_client, secrets_file):
    save(admin_client, smtp_username="mailer", smtp_password=SMTP_PASSWORD)

    assert SMTP_PASSWORD not in json.dumps(stored(), ensure_ascii=False)
    assert "smtp_password" in stored()
    assert json.loads(secrets_file.read_text())["SECRET_KEY"] == "stays"
    assert SMTP_PASSWORD not in secrets_file.read_text()
    assert "smtp_password" not in secrets_file.read_text()


def test_a_blank_password_keeps_the_saved_one(admin_client, mail):
    mail.accounts = {"mailer": SMTP_PASSWORD}
    save(admin_client, mail, smtp_username="mailer", smtp_password=SMTP_PASSWORD)
    save(admin_client, mail, smtp_username="mailer", smtp_from_name="New name")

    assert "Test email sent" in send_test(admin_client, mail, smtp_username="mailer")
    assert mail.signed_in == ["mailer"]


def test_the_password_can_be_removed(admin_client):
    page = save(admin_client, smtp_username="mailer", smtp_password=SMTP_PASSWORD)
    assert 'name="smtp_remove_password"' in page

    page = save(admin_client, smtp_remove_password="1")

    assert not stored().get("smtp_password")
    assert 'name="smtp_remove_password"' not in page


def test_no_page_shows_the_password(admin_client):
    pages = [
        save(admin_client, smtp_username="mailer", smtp_password=SMTP_PASSWORD),
        # A form with an error comes back with the values of the admin.
        save(admin_client, smtp_password=SMTP_PASSWORD, smtp_port="none"),
        admin_client.get("/settings/mailing", headers=HTMX).get_data(as_text=True),
        admin_client.get("/settings/general", headers=HTMX).get_data(as_text=True),
    ]
    encrypted = stored()["smtp_password"]
    for page in pages:
        assert "&lt;password&gt;" not in page and SMTP_PASSWORD not in page
        assert encrypted and encrypted not in page


def test_the_settings_of_the_wizard_have_no_mail_keys(admin_client, app):
    from app.blueprints.wizard.routes import _settings

    save(admin_client, smtp_username="mailer", smtp_password=SMTP_PASSWORD)

    with app.test_request_context():
        assert [key for key in _settings() if key.startswith("smtp")] == []


def test_a_password_that_wizarr_cannot_read(admin_client, mail, secrets_file):
    """For example a database from a backup, without its secrets file."""
    save(admin_client, mail, smtp_username="mailer", smtp_password=SMTP_PASSWORD)
    secrets_file.unlink()

    answer = send_test(admin_client, mail, smtp_username="mailer")

    assert "cannot read the saved password" in answer
    assert mail.connections == 0


# ─── The saved password belongs to the saved mail server ─────────────────


TYPE_AGAIN = "The mail server changed. Type the password again."


@pytest.fixture
def saved_server(admin_client, mail):
    """The first mail server, saved with its password."""
    save(admin_client, mail, smtp_username="mailer", smtp_password=SMTP_PASSWORD)
    return mail


@pytest.fixture
def other_server():
    with fake_smtp() as server:
        server.accounts = {"mailer": SMTP_PASSWORD}
        yield server


@pytest.mark.parametrize("enabled", ["1", None])
def test_another_host_needs_the_password(admin_client, saved_server, enabled):
    saved_server.accounts = {"mailer": SMTP_PASSWORD}
    before = stored()
    changes = {
        "smtp_host": "localhost",
        "smtp_username": "mailer",
        "smtp_enabled": enabled,
    }

    answer = send_test(admin_client, saved_server, **changes)
    page = save(admin_client, saved_server, **changes)

    assert "AUTH" not in saved_server.commands
    assert saved_server.connections == 0
    assert stored() == before
    assert TYPE_AGAIN in answer
    assert 'id="field-smtp_password-error"' in page and TYPE_AGAIN in page


def test_another_port_needs_the_password(admin_client, saved_server, other_server):
    """Another program can listen on another port of the same computer."""
    before = stored()

    answer = send_test(admin_client, other_server, smtp_username="mailer")
    page = save(admin_client, other_server, smtp_username="mailer")

    assert "AUTH" not in other_server.commands
    assert other_server.connections == 0
    assert stored() == before
    assert TYPE_AGAIN in answer and TYPE_AGAIN in page


def test_another_host_with_the_password(admin_client, saved_server, other_server):
    new = {"smtp_username": "mailer", "smtp_password": SMTP_PASSWORD}

    assert "Test email sent" in send_test(admin_client, other_server, **new)
    assert TYPE_AGAIN not in save(admin_client, other_server, **new)

    assert "Test email sent" in send_test(
        admin_client, other_server, smtp_username="mailer"
    )
    assert other_server.signed_in == ["mailer", "mailer"]


@pytest.mark.parametrize(
    ("saved", "typed"),
    [
        ("localhost", "LocalHost"),
        ("LOCALHOST", " localhost "),
        ("::1", "[::1]"),
    ],
)
def test_the_same_host_in_another_form(admin_client, saved, typed):
    login = {"smtp_username": "mailer"}
    save(admin_client, smtp_host=saved, smtp_password=SMTP_PASSWORD, **login)
    password = stored()["smtp_password"]

    page = save(admin_client, smtp_host=typed, smtp_from_name="New name", **login)

    assert TYPE_AGAIN not in page
    assert stored()["smtp_from_name"] == "New name"
    assert stored()["smtp_password"] == password


def test_another_username_on_the_same_server(admin_client, saved_server):
    saved_server.accounts = {"second": SMTP_PASSWORD}

    answer = send_test(admin_client, saved_server, smtp_username="second")

    assert "Test email sent" in answer
    assert saved_server.signed_in == ["second"]


@pytest.mark.parametrize(
    "changes",
    [
        {"smtp_username": "mailer", "smtp_remove_password": "1"},
        {"smtp_username": ""},
        {"smtp_username": "", "smtp_enabled": None},
    ],
)
def test_a_new_server_without_a_password(
    admin_client, saved_server, other_server, changes
):
    """The password of the first server does not stay for the second one."""
    saved_server.accounts = {"mailer": SMTP_PASSWORD}
    page = save(admin_client, other_server, **changes)

    assert TYPE_AGAIN not in page
    assert stored()["smtp_port"] == str(other_server.port)
    assert not stored()["smtp_password"]
    assert "A password is already stored" not in page

    # Not one step later either: the name comes back, or the first server.
    for server in (other_server, saved_server):
        save(admin_client, server, smtp_username="mailer")
        send_test(admin_client, server, smtp_username="mailer")
        assert server.signed_in == []


def test_no_server_has_no_password(admin_client, saved_server):
    page = save(admin_client, smtp_enabled=None, smtp_host="", smtp_username="mailer")

    assert TYPE_AGAIN not in page
    assert not stored()["smtp_password"]


def test_a_test_without_a_username_does_not_sign_in(
    admin_client, saved_server, other_server
):
    assert "Test email sent" in send_test(admin_client, other_server)

    assert "AUTH" not in other_server.commands


def test_the_password_stays_away_from_another_server_without_the_form(
    saved_server, other_server
):
    """The check of the form is not the only one: a save can come between."""
    settings = {**guest_email.get_smtp_settings(), "smtp_port": other_server.port}

    guest_email.send_test_email(settings, "admin@example.com")

    assert other_server.commands.count("AUTH") <= 1
    assert other_server.signed_in == []


def test_a_test_does_not_use_a_password_that_the_admin_removes(
    admin_client, saved_server
):
    saved_server.accounts = {"mailer": SMTP_PASSWORD}

    send_test(
        admin_client, saved_server, smtp_username="mailer", smtp_remove_password="1"
    )

    assert saved_server.signed_in == []


# ─── The form ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "host",
    [
        "169.254.169.254",
        "169.254.1.1",
        "169.254.1.3",
        "::ffff:169.254.1.2",
        "fd00:ec2::254",
        "[fe80::1]",
        "2852039166",
    ],
)
def test_the_host_cannot_be_a_cloud_metadata_address(admin_client, host):
    page = save(admin_client, smtp_host=host)

    assert "cloud metadata" in page
    assert "smtp_host" not in stored()
    assert "cloud metadata" in send_test(admin_client, smtp_host=host)


@pytest.mark.parametrize(
    "host", ["smtp://mail.example.com", "mail.example.com:25", "mail example", "a/b"]
)
def test_the_host_is_only_a_name(admin_client, host):
    page = save(admin_client, smtp_host=host)

    errors = re.findall(r'id="field-smtp_host-error"[^>]*>([^<]*)<', page)
    assert errors == ["Enter only a host name or an IP address, without a port."]
    assert "smtp_host" not in stored()


@pytest.mark.parametrize(
    "host",
    ["mail.example.com", "10.0.0.7", "mailpit", "::1", "169.254.1.2"],
)
def test_hosts_that_are_correct(admin_client, host):
    save(admin_client, smtp_host=f" {host} ")

    assert stored()["smtp_host"] == host


@pytest.mark.parametrize("port", ["abc", "", "99999999999999999999", "0"])
def test_a_port_that_is_not_correct_in_the_database(admin_client, port):
    db.session.add(Settings(key="smtp_port", value=port))
    db.session.commit()

    page = admin_client.get("/settings/mailing", headers=HTMX).get_data(as_text=True)

    assert 'value="587"' in page


@pytest.mark.parametrize(
    "failure",
    [
        "{not json",
        "[]",
        "{}",
        '{"event": "deleted", "username": "maya", "reason": "new", "answer": "", "at": "2026-12-28T10:00:00+00:00"}',
        '{"event": "deleted", "username": "maya", "reason": "timeout", "answer": "", "at": "today"}',
        '{"event": "deleted", "username": "maya", "reason": ["timeout"], "answer": "", "at": "2026-12-28T10:00:00+00:00"}',
    ],
)
def test_a_failure_that_is_not_correct_in_the_database(admin_client, failure):
    db.session.add(Settings(key="smtp_last_failure", value=failure))
    db.session.commit()

    response = admin_client.get("/settings/mailing", headers=HTMX)

    assert response.status_code == 200
    assert 'id="mail-failure"' not in response.get_data(as_text=True)


def test_both_encryptions_at_the_same_time(admin_client):
    page = save(admin_client, smtp_use_tls="1", smtp_use_ssl="1")

    assert "not both" in page
    assert "smtp_host" not in stored()


# ─── The test email ──────────────────────────────────────────────────────


def test_test_email_with_the_settings_of_the_form(admin_client, mail):
    """The admin can test the settings before the save."""
    mail.accounts = {"mailer": SMTP_PASSWORD}
    answer = send_test(
        admin_client,
        mail,
        smtp_enabled=None,
        smtp_username="mailer",
        smtp_password=SMTP_PASSWORD,
    )

    assert "Test email sent" in answer and "admin@example.com" in answer
    [message] = mail.messages
    assert message["To"] == "admin@example.com"
    assert message["From"] == "Northside <wizarr@example.com>"
    assert "test email" in str(message["Subject"]).lower()
    assert "Wizarr" in html_of(message) and "Wizarr" in text_of(message)
    assert not [key for key in stored() if key.startswith("smtp")]


@pytest.mark.parametrize(
    ("refuse", "words"),
    [
        ({"AUTH": "535 5.7.8 Bad login"}, ["username or the password", "535"]),
        ({"MAIL": "550 5.7.1 Not your address"}, ["sender address", "Not your"]),
        ({"RCPT": "550 5.1.1 No such user"}, ["the address", "No such user"]),
        ({"DATA": "554 5.7.1 <b>Spam</b>"}, ["refused the email", "&lt;b&gt;Spam"]),
        ({"CONNECT": "554 5.7.1 Go away"}, ["554 5.7.1 Go away"]),
    ],
)
def test_the_error_of_the_server_in_simple_words(admin_client, mail, refuse, words):
    mail.accounts = {"mailer": SMTP_PASSWORD}
    mail.refuse = refuse
    answer = send_test(
        admin_client, mail, smtp_username="mailer", smtp_password=SMTP_PASSWORD
    )

    for word in words:
        assert word in answer
    assert "Test email sent" not in answer
    assert "Traceback" not in answer and "SMTP" not in answer.replace("smtp_", "")


def test_no_password_in_the_error(admin_client, mail, caplog):
    """A server can repeat what it got."""
    import base64

    raw = f"\0mailer\0{SMTP_PASSWORD}".encode()
    mail.accounts = {"mailer": "another"}
    mail.refuse = {
        "AUTH": f"535 {SMTP_PASSWORD} {base64.b64encode(raw).decode()} is wrong"
    }
    with caplog.at_level(logging.DEBUG):
        answer = send_test(
            admin_client, mail, smtp_username="mailer", smtp_password=SMTP_PASSWORD
        )

    assert "is wrong" in answer
    for text in (answer, caplog.text):
        assert "server &lt;password&gt;" not in text and SMTP_PASSWORD not in text
        assert base64.b64encode(raw).decode() not in text


def test_no_server_at_the_address(admin_client):
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = str(unused.getsockname()[1])

    answer = send_test(admin_client, smtp_port=port)

    assert "refuses the connection" in answer


def test_a_host_name_that_does_not_exist(admin_client, monkeypatch):
    def no_address(*_args, **_kwargs):
        raise socket.gaierror(8, "nodename nor servname provided, or not known")

    monkeypatch.setattr(socket, "getaddrinfo", no_address)

    assert "cannot find" in send_test(admin_client, smtp_host="mail.example.invalid")


def test_a_name_that_leads_to_a_cloud_metadata_address(admin_client, mail, monkeypatch):
    from app.services import outbound

    monkeypatch.setattr(outbound, "_address_is_blocked", lambda ip: ip == "127.0.0.1")

    answer = send_test(admin_client, mail, smtp_host="localhost")

    assert "cloud metadata" in answer
    assert mail.commands == [] and mail.messages == []


class _Peer(socket.socket):
    """A connection to the fake server that shows another address."""

    address: str

    def getpeername(self):
        return (self.address, 587)


@pytest.mark.parametrize(
    ("address", "allowed"),
    [("169.254.1.2", True), ("169.254.1.1", False), ("169.254.1.3", False)],
)
def test_the_host_address_of_rootless_podman(
    admin_client, mail, monkeypatch, address, allowed
):
    """The mail server runs on the computer of the container."""
    connect, resolve = socket.create_connection, socket.getaddrinfo

    def names(host, *args, **kwargs):
        if host == "host.containers.internal":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 587))]
        return resolve(host, *args, **kwargs)

    def connect_to_the_fake(_address, *args, **kwargs):
        sock = connect(("127.0.0.1", mail.port), *args, **kwargs)
        peer = _Peer(fileno=sock.detach())
        peer.settimeout(5)
        peer.address = address
        return peer

    monkeypatch.setattr(socket, "create_connection", connect_to_the_fake)
    monkeypatch.setattr(socket, "getaddrinfo", names)

    answer = send_test(admin_client, mail, smtp_host="host.containers.internal")

    assert ("Test email sent" in answer) is allowed
    assert ("cloud metadata" in answer) is not allowed
    assert (mail.commands == []) is not allowed


@pytest.mark.parametrize("limits", [(0.3, 5), (5, 0.3)])
def test_a_server_that_does_not_answer(admin_client, mail, monkeypatch, limits):
    """The shorter of the two limits counts."""
    monkeypatch.setattr("app.services.smtp.TIMEOUT", limits[0])
    monkeypatch.setattr("app.services.smtp.TOTAL", limits[1])
    mail.silent = True
    start = time.monotonic()

    assert "did not answer" in send_test(admin_client, mail)

    assert time.monotonic() - start < 3


@pytest.mark.parametrize(
    ("drip", "changes"),
    [
        ("CONNECT", {}),
        ("EHLO", {}),
        ("TLS", {"smtp_use_ssl": "1"}),
        ("TLS", {"smtp_use_tls": "1"}),
        ("AUTH", {"smtp_username": "mailer", "smtp_password": SMTP_PASSWORD}),
        ("MAIL", {}),
        ("DATA", {}),
    ],
)
def test_an_answer_that_never_ends(
    admin_client, mail, monkeypatch, tmp_path, drip, changes
):
    """The time is over, although the server says something all the time."""
    monkeypatch.setattr("app.services.smtp.TIMEOUT", 0.3)
    monkeypatch.setattr("app.services.smtp.TOTAL", 0.8, raising=False)
    mail.drip = drip
    mail.accounts = {"mailer": SMTP_PASSWORD}
    if drip == "TLS":
        mail.tls = self_signed_context(tmp_path)
        mail.implicit_tls = "smtp_use_ssl" in changes
    stop = threading.Timer(8, mail._stop.set)
    stop.start()
    start = time.monotonic()

    answer = send_test(admin_client, mail, **changes)

    stop.cancel()
    assert time.monotonic() - start < 6
    assert "did not answer" in answer
    assert mail.connections == 1


def test_a_long_answer_without_a_pause(admin_client, mail):
    """The memory of Wizarr does not take it all."""
    mail.drip, mail.flood = "EHLO", True
    stop = threading.Timer(8, mail._stop.set)
    stop.start()
    start = time.monotonic()

    answer = send_test(admin_client, mail)

    stop.cancel()
    assert time.monotonic() - start < 6
    assert "did not answer" in answer


@pytest.fixture
def clock(monkeypatch):
    """The clock of smtp.py. Only the test moves it, so nobody waits."""
    clock = SimpleNamespace(now=0.0)
    now = SimpleNamespace(monotonic=lambda: clock.now)
    monkeypatch.setattr("app.services.smtp.time", now)
    return clock


@pytest.mark.parametrize(
    ("seconds", "commands"),
    [
        ({"EHLO": 25, "MAIL": 25}, ["EHLO", "AUTH", "MAIL", "RCPT", "DATA", "QUIT"]),
        ({"EHLO": 31}, ["EHLO"]),
        ({"MAIL": 31}, ["EHLO", "AUTH", "MAIL"]),
    ],
)
def test_30_seconds_for_a_connection_and_for_a_message(
    admin_client, mail, clock, seconds, commands
):
    def wait(verb):
        clock.now += seconds.get(verb, 0)

    mail.on_command = wait
    mail.accounts = {"mailer": SMTP_PASSWORD}

    answer = send_test(
        admin_client, mail, smtp_username="mailer", smtp_password=SMTP_PASSWORD
    )

    assert mail.commands == commands
    sent = "QUIT" in commands
    assert ("Test email sent" in answer) is sent
    assert ("did not answer" in answer) is not sent


def test_one_clock_for_all_addresses_of_a_host(monkeypatch, clock):
    tried = []

    def resolve(*_args, **_kwargs):
        return [(2, 1, 6, "", (f"10.0.0.{i}", 587)) for i in range(1, 6)]

    def no_answer(address, timeout):
        tried.append((address[0], timeout))
        clock.now += timeout
        raise TimeoutError

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", no_answer)
    server = MailServer("mail.example.com", 587)

    with Mailer() as mailer:
        error = mailer.send(server, EmailMessage())

    assert error == MailError("timeout", server_is_down=True)
    assert tried == [("10.0.0.1", 10), ("10.0.0.2", 10), ("10.0.0.3", 10)]


@pytest.mark.parametrize("fault", ["closes", "never ends"])
def test_a_problem_after_the_server_took_the_email(
    admin_client, mail, monkeypatch, fault
):
    monkeypatch.setattr("app.services.smtp.TOTAL", 1, raising=False)
    if fault == "closes":
        mail.close_at = {"QUIT": 0}
    else:
        mail.drip = "QUIT"
        stop = threading.Timer(8, mail._stop.set)
        stop.daemon = True
        stop.start()
    start = time.monotonic()

    assert "Test email sent" in send_test(admin_client, mail)

    assert time.monotonic() - start < 6
    assert len(mail.messages) == 1


def test_no_database_connection_is_in_use_during_a_test(admin_client, mail):
    db.session.remove()
    pool, seen = db.engine.pool, []
    mail.on_message = lambda _message: seen.append(pool.checkedout())

    assert "Test email sent" in send_test(admin_client, mail)

    assert seen == [0]


def test_starttls(admin_client, mail, tmp_path):
    mail.tls = self_signed_context(tmp_path)
    mail.accounts = {"mailer": SMTP_PASSWORD}
    login = {"smtp_username": "mailer", "smtp_password": SMTP_PASSWORD}

    refused = send_test(
        admin_client, mail, smtp_use_tls="1", smtp_verify_cert="1", **login
    )
    assert "certificate" in refused
    assert mail.signed_in == []

    assert "Test email sent" in send_test(admin_client, mail, smtp_use_tls="1", **login)
    assert mail.commands.index("STARTTLS") < mail.commands.index("AUTH")


def test_text_from_before_the_tls_handshake_is_not_used(admin_client, mail, tmp_path):
    """Somebody on the way can add it. Here it says that there is no login."""
    mail.tls = self_signed_context(tmp_path)
    mail.accounts = {"mailer": SMTP_PASSWORD}
    mail.before_tls = "250 mail.example.com"
    login = {"smtp_username": "mailer", "smtp_password": SMTP_PASSWORD}

    answer = send_test(admin_client, mail, smtp_use_tls="1", **login)

    assert "Test email sent" in answer
    assert mail.signed_in == ["mailer"]


def test_tls_from_the_start(admin_client, mail, tmp_path):
    mail.tls, mail.implicit_tls = self_signed_context(tmp_path), True

    assert "certificate" in send_test(
        admin_client, mail, smtp_use_ssl="1", smtp_verify_cert="1"
    )
    assert "Test email sent" in send_test(admin_client, mail, smtp_use_ssl="1")


def test_no_password_without_the_encryption_that_the_admin_chose(admin_client, mail):
    mail.accounts = {"mailer": SMTP_PASSWORD}
    answer = send_test(
        admin_client,
        mail,
        smtp_use_tls="1",
        smtp_username="mailer",
        smtp_password=SMTP_PASSWORD,
    )

    assert "STARTTLS" in answer
    assert "AUTH" not in mail.commands


def test_tls_on_the_port_of_a_server_without_tls(admin_client, mail):
    answer = send_test(admin_client, mail, smtp_use_ssl="1")

    assert "secure connection" in answer


@pytest.mark.parametrize(
    "to", ["", "nobody", "a@example.com, b@example.com", "a@example..com"]
)
def test_the_test_needs_one_address(admin_client, mail, to):
    assert "email address" in send_test(admin_client, mail, to=to)
    assert mail.connections == 0


@pytest.mark.parametrize("sender", ["wizarr@exämple.com", "wïzarr@example.com"])
def test_a_sender_with_special_letters(admin_client, mail, sender):
    """The fake server does not know such addresses, as many real servers."""
    answer = send_test(admin_client, mail, smtp_from_address=sender)

    assert "Test email sent" in answer or "did not go out" in answer


def test_only_an_admin_can_open_and_save_the_settings(client, admin_user, session):
    page = client.get("/settings/mailing", headers=HTMX)
    save = client.post("/settings/mailing", data=form(), headers=HTMX)

    for response in (page, save):
        assert response.status_code == 302
        assert "/login" in response.headers["Location"]
    assert "smtp_host" not in stored()


def test_only_an_admin_can_send_a_test(client, session, mail):
    response = client.post("/settings/mailing/test", data=form(mail, test_address="a"))

    assert response.status_code in (302, 401)
    assert mail.connections == 0


def test_the_test_is_a_post_with_a_csrf_token(admin_client, admin_user, app):
    assert admin_client.get("/settings/mailing/test").status_code == 405

    class CsrfConfig(TestConfig):
        WTF_CSRF_ENABLED = True

    client = create_app(CsrfConfig).test_client()  # type: ignore[arg-type]
    with client.session_transaction() as session:
        session["_user_id"] = admin_user.get_id()
        session["_fresh"] = True

    assert client.post("/settings/mailing/test", data=form()).status_code == 400


def test_a_test_email_clears_the_last_failure(admin_client, session, mail):
    guest_email.save_failure(
        "deleted", "maya", MailError("recipient", "550 5.1.1 No such user")
    )
    page = admin_client.get("/settings/mailing", headers=HTMX).get_data(as_text=True)
    assert "550 5.1.1 No such user" in page and "maya" in page

    send_test(admin_client, mail)

    page = admin_client.get("/settings/mailing", headers=HTMX).get_data(as_text=True)
    assert "550 5.1.1 No such user" not in page

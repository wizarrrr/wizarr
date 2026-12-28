"""Send emails through the mail server of the admin (Settings > Mailing).

``Mailer.send`` never raises. Each email that did not go out gives a
``MailError``, with a reason in simple words for the admin.
"""

import base64
import contextlib
import io
import smtplib
import socket
import ssl
import time
from dataclasses import dataclass, field, replace
from email.message import EmailMessage

from flask_babel import lazy_gettext as _l

from app.services import outbound

TIMEOUT = 10.0  # seconds without a sign of the mail server
# A connection with its sign-in ends after this time, and each message too.
TOTAL = 30.0  # seconds
MAX_ANSWERS = 100_000  # bytes, in the same time

# The reason of a MailError, in the words for the admin.
REASONS = {
    "host": _l("Wizarr cannot find the mail server. Check the host."),
    "refused": _l(
        "The mail server refuses the connection. Check the host and the port."
    ),
    "timeout": _l(
        "The mail server did not answer. Check the host, the port and the encryption."
    ),
    "unreachable": _l("Wizarr cannot reach the mail server. Check the host."),
    "blocked": _l("Wizarr does not connect to a cloud metadata address."),
    "encryption": _l(
        "The secure connection failed. Check that the port and the encryption belong together."
    ),
    "certificate": _l(
        "The certificate of the mail server is not valid for this host. Use the host name of the certificate. For a server of your own with a self-signed certificate, turn off the check of the certificate."
    ),
    "no_starttls": _l(
        "The mail server does not offer STARTTLS on this port. Wizarr did not sign in."
    ),
    "no_login": _l(
        "The mail server does not accept a username on this connection. Turn on the encryption, or remove the username."
    ),
    "login": _l(
        "The mail server refused the username or the password. Some providers need an app password."
    ),
    "login_characters": _l(
        "The username or the password has a special letter that Wizarr cannot send, for example ü. Use another password."
    ),
    "saved_password": _l("Wizarr cannot read the saved password. Type it again."),
    "sender": _l("The mail server refused the sender address."),
    "recipient": _l("The mail server refused the address of the recipient."),
    "message": _l("The mail server refused the email."),
    "other": _l("The mail server did not take the email."),
}


@dataclass(frozen=True)
class MailServer:
    host: str
    port: int
    username: str = ""
    password: str = field(default="", repr=False)
    starttls: bool = True
    tls: bool = False
    verify_certificate: bool = True


@dataclass(frozen=True)
class MailError:
    reason: str  # a key of REASONS
    answer: str = ""  # what the mail server said, without the password
    # The mail server does not work: the next message has the same problem.
    server_is_down: bool = False


class _Problem(Exception):
    """A problem that smtplib has no exception for."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _SMTP(smtplib.SMTP):
    """One connection with a clock.

    The timeout of a socket is only for one step, so a server that says one
    byte from time to time could hold the connection for ever.
    """

    def start_clock(self) -> None:
        self._end = time.monotonic() + TOTAL
        self._received = 0
        self.has_text = False

    def _time_for_a_step(self) -> float:
        left = self._end - time.monotonic()
        if left <= 0 or self._received > MAX_ANSWERS:
            raise TimeoutError
        return min(TIMEOUT, left)

    def _set_time_for_tls(self, sock: socket.socket) -> None:
        """The handshake can come next. It uses the timeout of the socket."""
        left = self._end - time.monotonic()
        sock.settimeout(max(0.001, min(TIMEOUT, left)))

    def _get_socket(self, host, port, timeout):  # noqa: ARG002 - the clock decides
        self.start_clock()
        error: OSError | None = None
        # As socket.create_connection, with one clock for all addresses.
        for *_kind, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
            try:
                step = self._time_for_a_step()
                sock = socket.create_connection((str(address[0]), port), step)
            except OSError as exc:
                error = exc
            else:
                outbound.check_peer(sock)
                self._set_time_for_tls(sock)
                return sock
        raise error or OSError("no address")

    def send(self, s):
        if self.sock:
            self.sock.settimeout(self._time_for_a_step())
        # smtplib sends the commands as str, and the text of a message as bytes.
        self.has_text = self.has_text or isinstance(s, bytes)
        super().send(s)

    def getreply(self):
        if self.file is None:
            self.file = io.BufferedReader(_Answers(self))
        answer = super().getreply()
        if self.sock:
            self._set_time_for_tls(self.sock)
        return answer

    def receive(self, buffer) -> int:
        assert self.sock is not None
        self.sock.settimeout(self._time_for_a_step())
        size = self.sock.recv_into(buffer)
        self._received += size
        return size


class _Answers(io.RawIOBase):
    """What the mail server says. The clock of the client counts here."""

    def __init__(self, client: _SMTP):
        super().__init__()
        self._client = client

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        return self._client.receive(buffer)


class _SMTPS(smtplib.SMTP_SSL, _SMTP):
    """Checks the address before the TLS handshake (the order of the classes)."""


class Mailer:
    """Sends messages, over one connection when the mail server allows it.

    Many servers close the connection after a number of messages. Then the
    next message gets a new connection. When the new one closes too and took no
    message, the server is down, and there is no third try.
    """

    def __init__(self) -> None:
        self._server: MailServer | None = None
        self._client: _SMTP | None = None
        self._reconnected = False
        self._taken = 0  # the messages that this connection took

    def __enter__(self) -> "Mailer":
        return self

    def __exit__(self, *_exc) -> None:
        self._close()

    def send(self, server: MailServer, message: EmailMessage) -> MailError | None:
        """Send *message*. Returns the problem, or None."""
        if server != self._server:
            self._close()
            self._server = server
        while True:
            try:
                client = self._client or self._connect(server)
            except Exception as exc:
                return self._give_up(_error(exc, server))
            try:
                client.start_clock()
                client.send_message(message)
            except Exception as exc:
                error = _error(exc, server)
                if self._still_open(client, exc):
                    return error
                self._client = None
                if self._reconnected and not self._taken:
                    return self._give_up(error)
                self._reconnected = True
                # A server that has the text can have the email: never send it
                # again. A server that was too slow gets no second try.
                if client.has_text or error.reason == "timeout":
                    return error
            else:
                self._taken += 1
                return None

    def _connect(self, server: MailServer) -> _SMTP:
        self._client = _connect(server)
        self._taken = 0
        return self._client

    def _give_up(self, error: MailError) -> MailError:
        """The next message starts from the beginning."""
        self._reconnected = False
        return replace(error, server_is_down=True)

    @staticmethod
    def _still_open(client: _SMTP, exc: Exception) -> bool:
        """True when the connection can take the next message."""
        if (
            isinstance(exc, TimeoutError) or _code_and_text(exc)[0] == 421
        ):  # "I close now"
            client.close()
        elif client.sock and isinstance(exc, smtplib.SMTPDataError):
            # smtplib does not end a message that was refused at DATA.
            with contextlib.suppress(OSError):
                client.rset()
        return client.sock is not None

    def _close(self) -> None:
        # The server has the emails already, so a problem here is not an error.
        if self._client:
            with contextlib.suppress(OSError):
                self._client.quit()
            self._client.close()
        self._client = None
        self._reconnected = False


def _connect(server: MailServer) -> _SMTP:
    context = ssl.create_default_context()
    if not server.verify_certificate:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    if server.tls:
        client: _SMTP = _SMTPS(server.host, server.port, context=context)
    else:
        client = _SMTP(server.host, server.port)
    try:
        if server.starttls and not server.tls:
            client.ehlo_or_helo_if_needed()
            if not client.has_extn("starttls"):
                raise _Problem("no_starttls")
            client.starttls(context=context)
        if server.username:
            client.ehlo_or_helo_if_needed()
            if not client.has_extn("auth"):
                raise _Problem("no_login")
            client.login(server.username, server.password)
    except Exception:
        client.close()
        raise
    return client


# The first class that fits gives the reason. Most of them are OSErrors.
_REASON_OF = (
    (outbound.BlockedAddress, "blocked"),
    (smtplib.SMTPAuthenticationError, "login"),
    (smtplib.SMTPSenderRefused, "sender"),
    (smtplib.SMTPRecipientsRefused, "recipient"),
    (smtplib.SMTPDataError, "message"),
    (smtplib.SMTPException, "other"),
    (UnicodeEncodeError, "login_characters"),
    (ssl.SSLCertVerificationError, "certificate"),
    (ssl.SSLError, "encryption"),
    (socket.gaierror, "host"),
    (TimeoutError, "timeout"),
    (ConnectionRefusedError, "refused"),
    (OSError, "unreachable"),
)


def _error(exc: Exception, server: MailServer) -> MailError:
    if isinstance(exc, _Problem):
        return MailError(exc.reason)
    if isinstance(exc, smtplib.SMTPServerDisconnected) and isinstance(
        exc.__context__, OSError
    ):
        # smtplib hides a timeout in this exception.
        exc = exc.__context__
    reason = next((name for kind, name in _REASON_OF if isinstance(exc, kind)), "other")
    return MailError(reason, _answer(exc, server))


def _code_and_text(exc: Exception) -> tuple[int, bytes | str]:
    """The answer of the mail server in *exc*, or 0."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return next(iter(exc.recipients.values()))
    if isinstance(exc, smtplib.SMTPResponseException):
        return exc.smtp_code, exc.smtp_error
    return 0, ""


def _answer(exc: Exception, server: MailServer) -> str:
    """The answer of the mail server. It can repeat what it got: no password."""
    code, text = _code_and_text(exc)
    if not code:
        return ""
    if isinstance(text, bytes):
        text = text.decode(errors="replace")
    answer = " ".join(f"{code} {text}".split())
    if server.password:
        plain, login = server.password, f"\0{server.username}\0{server.password}"
        for secret in (
            base64.b64encode(login.encode()).decode(),
            base64.b64encode(plain.encode()).decode(),
            " ".join(plain.split()),
        ):
            answer = answer.replace(secret, "***")
    return answer[:300]

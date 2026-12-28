"""Send emails through the mail server of the admin (Settings > Mailing).

``send`` never raises. Each email that did not go out gives a ``MailError``,
with a reason in simple words for the admin.
"""

import base64
import contextlib
import smtplib
import socket
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage

from flask_babel import lazy_gettext as _l

from app.services import outbound

TIMEOUT = 10.0  # seconds, for the connection and for each answer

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


class _Problem(Exception):
    """A problem that smtplib has no exception for."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _SMTP(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        sock = super()._get_socket(host, port, timeout)  # ty: ignore[missing-attribute]
        return outbound.check_peer(sock)


class _SMTPS(smtplib.SMTP_SSL, _SMTP):
    """Checks the address before the TLS handshake (the order of the classes)."""


def send(server: MailServer, messages: list[EmailMessage]) -> list[MailError | None]:
    """Send *messages* over one connection. Returns the error of each, or None."""
    try:
        client = _connect(server)
    except Exception as exc:
        return [_error(exc, server)] * len(messages)
    errors: list[MailError | None] = []
    for message in messages:
        try:
            client.send_message(message)
            errors.append(None)
        except Exception as exc:
            errors.append(_error(exc, server))
    # The server has the emails already, so a problem here is not an error.
    with contextlib.suppress(OSError):
        client.quit()
    return errors


def _connect(server: MailServer) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if not server.verify_certificate:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    if server.tls:
        client: smtplib.SMTP = _SMTPS(
            server.host, server.port, timeout=TIMEOUT, context=context
        )
    else:
        client = _SMTP(server.host, server.port, timeout=TIMEOUT)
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


def _answer(exc: Exception, server: MailServer) -> str:
    """The answer of the mail server. It can repeat what it got: no password."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        [(code, text), *_others] = exc.recipients.values()
    elif isinstance(exc, smtplib.SMTPResponseException):
        code, text = exc.smtp_code, exc.smtp_error
    else:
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

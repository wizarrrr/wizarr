"""The emails to guests: an account is active, expired or deleted.

The code that adds or removes an account takes a copy of it (``account_of``),
and calls ``joined``, ``removed`` or ``expired`` after its commit. At the end
of the request (or of ``collect``), each guest gets one email with all servers
of the event. One background thread sends the emails, so nobody waits for the
mail server, also not a stop of Wizarr. A fault here changes nothing for the
guest (``_never_fails``). The admin sees the last failure in Settings > Mailing.
"""

from __future__ import annotations

import atexit
import contextlib
import functools
import json
import logging
import re
import threading
from collections import deque
from collections.abc import Callable, Generator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path
from typing import Any, cast

from babel.lists import format_list
from cryptography.fernet import InvalidToken
from flask import (
    Flask,
    after_this_request,
    current_app,
    has_request_context,
    request,
)
from flask_babel import force_locale, get_locale
from flask_babel import gettext as _

from app.extensions import _normalize_locale, db
from app.models import Invitation, Settings, User
from app.services import plex_join, smtp
from app.services.ldap.encryption import decrypt_credential, encrypt_credential
from app.utils.urls import http_url

# ─── Settings ────────────────────────────────────────────────────────────
# Each key starts with "smtp_": wizard/routes.py leaves out keys with this start.

SMTP_SETTING_DEFAULTS: dict[str, Any] = {
    "smtp_enabled": False,
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_username": "",
    "smtp_from_address": "",
    "smtp_from_name": "Wizarr",
    "smtp_use_tls": True,
    "smtp_use_ssl": False,
    "smtp_verify_cert": True,
    "smtp_language": "en",
}
# Encrypted. It belongs to the saved mail server: see _is_saved_server().
_PASSWORD_KEY = "smtp_password"  # noqa: S105
_FAILURE_KEY = "smtp_last_failure"


def _language(value: Any) -> str:
    return _normalize_locale(value) or current_app.config.get(
        "BABEL_DEFAULT_LOCALE", "en"
    )


def _port(value: str | None) -> int:
    with contextlib.suppress(ValueError):
        if 1 <= (port := int(value or "")) <= 65535:
            return port
    return SMTP_SETTING_DEFAULTS["smtp_port"]


def _value(key: str) -> str:
    row = Settings.query.filter_by(key=key).first()
    return (row.value if row else None) or ""


def _is_on() -> bool:
    return _value("smtp_enabled") == "true"


def _store(key: str, value: str) -> None:
    row = Settings.query.filter_by(key=key).first()
    if row:
        row.value = value
    else:
        db.session.add(Settings(key=key, value=value))


def get_smtp_settings() -> dict[str, Any]:
    """The settings of the mail server, without the password."""
    settings = SMTP_SETTING_DEFAULTS.copy()
    for row in Settings.query.filter(Settings.key.in_(settings)):
        default = SMTP_SETTING_DEFAULTS[row.key]
        if isinstance(default, bool):
            settings[row.key] = row.value == "true"
        elif row.key == "smtp_port":
            settings[row.key] = _port(row.value)
        elif row.key == "smtp_language":
            settings[row.key] = _language(row.value)
        else:
            settings[row.key] = row.value or default
    return settings


def _is_saved_server(settings: dict[str, Any]) -> bool:
    """True when *settings* have the host and the port of the saved server.

    The saved password is only for this server. The port counts too: another
    program can listen on another port of the same computer. The username does
    not count, because the same server gets the password.
    """

    def server(values: dict[str, Any]) -> tuple[str, int]:
        port = values["smtp_port"] or SMTP_SETTING_DEFAULTS["smtp_port"]
        return (values["smtp_host"] or "").lower(), port

    saved = get_smtp_settings()
    return server({**saved, **settings}) == server(saved)


def needs_password_again(form: dict[str, Any]) -> bool:
    """True when *form* has another server and a username, but no password."""
    return bool(
        form["smtp_host"]
        and form["smtp_username"]
        and not form["smtp_password"]
        and not form["smtp_remove_password"]
        and has_smtp_password()
        and not _is_saved_server(form)
    )


def save_smtp_settings(data: dict[str, Any]) -> None:
    """Save the form. An empty password keeps the saved one for its server."""
    keep_password = _is_saved_server(data) and not data.get("smtp_remove_password")
    for key, default in SMTP_SETTING_DEFAULTS.items():
        if key not in data:
            continue
        value = data[key]
        if isinstance(default, bool):
            value = "true" if value else "false"
        elif key == "smtp_language":
            value = _language(value)
        _store(key, "" if value is None else str(value))
    if password := data.get("smtp_password"):
        _store(_PASSWORD_KEY, encrypt_credential(password))
    elif not keep_password:
        _store(_PASSWORD_KEY, "")
    _store(_FAILURE_KEY, "")
    db.session.commit()


def has_smtp_password() -> bool:
    return bool(_value(_PASSWORD_KEY))


def _mail_server(settings: dict[str, Any]) -> smtp.MailServer:
    """The mail server of *settings*: the saved settings, or a form."""
    password = settings.get("smtp_password")
    if (
        not password
        and not settings.get("smtp_remove_password")
        and _is_saved_server(settings)
    ):
        password = decrypt_credential(_value(_PASSWORD_KEY))
    return smtp.MailServer(
        host=settings["smtp_host"],
        port=settings["smtp_port"],
        username=settings["smtp_username"],
        password=password or "",
        starttls=settings["smtp_use_tls"],
        tls=settings["smtp_use_ssl"],
        verify_certificate=settings["smtp_verify_cert"],
    )


# ─── The last failure, for the admin ─────────────────────────────────────


def save_failure(event: str, username: str, error: smtp.MailError) -> None:
    failure = {
        "event": event,
        "username": username,
        "reason": error.reason,
        # The answer often has the address of the guest.
        "answer": re.sub(r"\S+@\S+", "***", error.answer),
        "at": datetime.now(UTC).isoformat(),
    }
    _store(_FAILURE_KEY, json.dumps(failure))
    db.session.commit()


def clear_failure() -> None:
    if _value(_FAILURE_KEY):
        _store(_FAILURE_KEY, "")
        db.session.commit()


def last_failure() -> dict[str, Any] | None:
    """The last email that did not go out since the last save or test."""
    if not (stored := _value(_FAILURE_KEY)):
        return None
    try:
        failure = json.loads(stored)
        return {
            "subject": _headline(failure["event"], plex=False),
            "username": failure["username"],
            "problem": smtp.REASONS[failure["reason"]],
            "answer": failure["answer"],
            "at": datetime.fromisoformat(failure["at"]),
        }
    except (LookupError, TypeError, ValueError) as exc:
        logging.warning("The saved email failure is broken: %s", type(exc).__name__)
        return None


# ─── Which email goes to whom ────────────────────────────────────────────


@dataclass(frozen=True)
class Account:
    """A copy of an account: the email goes out after the row is deleted."""

    user_id: int
    username: str
    address: str
    server_name: str
    server_type: str
    server_url: str | None
    expires: datetime | None
    # What the expiry did with the account.
    expiry_action: str = ""


_Notes = list[tuple[str, Account]]

_collecting: ContextVar[_Notes | None] = ContextVar("guest_emails", default=None)
_NOTES = "wizarr.guest_emails"


def _never_fails[**P, T](hook: Callable[P, T]) -> Callable[P, T | None]:
    """For each function that a join, a delete or an expiry calls.

    A fault here gives no email, and the caller goes on. The queries here do
    not save the pending rows of the caller: an error in these rows belongs to
    the caller, who then still has a session that works.
    """

    @functools.wraps(hook)
    def guarded(*args: P.args, **kwargs: P.kwargs) -> T | None:
        try:
            with db.session.no_autoflush:
                return hook(*args, **kwargs)
        except Exception as exc:
            # The text of the exception can have an address.
            name = getattr(hook, "__name__", "")
            logging.error("No email to a guest: %s in %s", type(exc).__name__, name)
            return None

    return guarded


def is_address(text: str) -> bool:
    """True for one address, and not for "empty" or "None" of an import."""
    from app.services.media.client_base import EMAIL_RE

    try:
        return bool(EMAIL_RE.fullmatch(text) and Address(addr_spec=text))
    except (ValueError, MessageError):
        return False


@_never_fails
def account_of(user: User, expiry_action: str = "") -> Account | None:
    """Copy *user*, before its row changes. None when no email can go out."""
    if not _is_on():
        return None
    address = (user.email or "").strip()
    server = user.server
    if server is None or not is_address(address):
        return None
    return Account(
        user_id=user.id,
        username=user.username or "",
        address=address,
        server_name=_one_line(server.name),
        server_type=server.server_type,
        # Never the internal address (server.url).
        server_url=http_url(server.external_url),
        expires=user.expires,
        expiry_action=expiry_action,
    )


@_never_fails
def joined(invitation: Invitation, account: Account | None) -> None:
    """A guest used *invitation* for the new *account*, and that is saved."""
    if (
        account
        and account.server_type == "plex"
        and any(
            server.server_type != "plex" for server in cast(Any, invitation.servers)
        )
    ):
        # The guest still chooses a password for the other servers. That step
        # sends one email for all servers (joined_with_plex).
        return
    _note("activated", account)


@_never_fails
def joined_with_plex(plex_user: User) -> None:
    """Add the Plex servers to the email of the password step, one time."""
    if plex_join.flag("plex_email") or not _is_on():
        return
    plex_join.set_flag("plex_email", True)
    for user in User.query.filter_by(code=plex_user.code, email=plex_user.email):
        account = account_of(user)
        if account and account.server_type == "plex":
            _note("activated", account)


@_never_fails
def removed(account: Account | None) -> None:
    """The server confirmed the delete, and the delete is saved."""
    _note("deleted", account)


@_never_fails
def expired(account: Account | None) -> None:
    """The expiry ended the access on the server, and that is saved."""
    _note("expired", account)


@contextlib.contextmanager
def collect() -> Generator[None]:
    """Send the emails of this block at its end, one for each guest."""
    notes: _Notes = []
    token = _collecting.set(notes)
    try:
        yield
    finally:
        _collecting.reset(token)
        _send(notes)


def _note(event: str, account: Account | None) -> None:
    if account is None:
        return
    notes = _collecting.get()
    if notes is None and has_request_context():
        notes = request.environ.get(_NOTES)
        if notes is None:
            notes = request.environ[_NOTES] = []
            after_this_request(_send_notes_of_request)
    if notes is None:
        _send([(event, account)])
    else:
        notes.append((event, account))


def _send_notes_of_request(response):
    _send(request.environ[_NOTES])
    return response


@_never_fails
def _send(notes: _Notes) -> None:
    emails: dict[tuple[str, str], dict[int, Account]] = {}
    for event, account in notes:
        accounts = emails.setdefault((event, account.address.lower()), {})
        accounts[account.user_id] = account
    if emails:
        _outbox.add(
            current_app._get_current_object(),  # type: ignore[attr-defined]
            [
                (event, [*accounts.values()])
                for (event, _to), accounts in emails.items()
            ],
        )


# ─── The thread that sends ───────────────────────────────────────────────

_Email = tuple[str, list[Account]]  # the event, and the accounts of one guest

# Wizarr stops: the time for the emails that wait. A good mail server needs less.
STOP_TIME = 1.5  # seconds


class _Outbox:
    """The emails that wait. One thread sends them in order, and then ends.

    It is a daemon thread, because Python waits for all other threads at the
    end of the process.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # The first one goes out now. It stays here until its result is known.
        self._waiting: deque[tuple[Flask, _Email]] = deque()
        self._thread: threading.Thread | None = None
        self._stopped = False

    def add(self, app: Flask, emails: list[_Email]) -> None:
        with self._lock:
            self._waiting.extend((app, email) for email in emails)
            # A fork copies the variable, but not the thread.
            if self._thread is None or not self._thread.is_alive():
                thread = threading.Thread(
                    target=self._run, name="wizarr-email", daemon=True
                )
                thread.start()
                self._thread = thread

    def stop(self) -> None:
        """Wizarr stops. Emails that still wait after STOP_TIME do not go out."""
        if thread := self._thread:
            thread.join(STOP_TIME)
        with self._lock:
            self._stopped = True
            lost = len(self._waiting)
        if lost:
            logging.warning(
                "Wizarr stops. Emails to guests that did not go out: %s", lost
            )

    def _first(self) -> tuple[Flask, _Email] | None:
        with self._lock:
            if self._waiting and not self._stopped:
                return self._waiting[0]
            self._thread = None
            return None

    def _run(self) -> None:
        with smtp.Mailer() as mailer:
            while first := self._first():
                done = [first[1]]
                try:
                    self._send(mailer, *first, done)
                except Exception as exc:
                    # The text of the exception can have an address.
                    logging.error("An email to a guest failed: %s", type(exc).__name__)
                with self._lock:
                    for _email in done:
                        self._waiting.popleft()

    def _send(
        self, mailer: smtp.Mailer, app: Flask, email: _Email, done: list[_Email]
    ) -> None:
        """Send *email*. *done* gets the other emails that fail with it.

        The app context has its own database session, which ends with it. So no
        transaction is open while the mail server answers.
        """
        with app.app_context():
            letter = _letter(*email)
        if letter is None:
            return
        error = letter if isinstance(letter, smtp.MailError) else mailer.send(*letter)
        if error and error.server_is_down:
            # They would only wait for the same problem, one after the other.
            with self._lock:
                done[:] = [waiting for _app, waiting in self._waiting]
        with app.app_context():
            _record(done, error)


_outbox = _Outbox()
atexit.register(_outbox.stop)


def _letter(
    event: str, accounts: list[Account]
) -> tuple[smtp.MailServer, EmailMessage] | smtp.MailError | None:
    """The mail server and the message, or None when the emails are off now."""
    settings = get_smtp_settings()
    if not settings["smtp_enabled"]:
        logging.info("The emails to guests are off, so an email did not go out")
        return None
    try:
        server = _mail_server(settings)
    except InvalidToken:
        return smtp.MailError("saved_password")
    with force_locale(settings["smtp_language"]):
        return server, _guest_message(settings, event, accounts)


def _record(emails: list[_Email], error: smtp.MailError | None) -> None:
    """The result of *emails*, for the log and for the admin."""
    for event, accounts in emails:
        user_ids = ", ".join(str(account.user_id) for account in accounts)
        if error is None:
            logging.info("Sent the email '%s' for user %s", event, user_ids)
        else:
            logging.warning(
                "Could not send the email '%s' for user %s: %s",
                event,
                user_ids,
                error.reason,
            )
    if error:
        event, accounts = emails[-1]
        save_failure(event, accounts[0].username, error)


def send_test_email(settings: dict[str, Any], address: str) -> smtp.MailError | None:
    """Send the test email now, and return the problem or None."""
    try:
        server = _mail_server(settings)
    except InvalidToken:
        return smtp.MailError("saved_password")
    db.session.rollback()
    with force_locale(settings["smtp_language"]):
        message = _message(
            settings, address, _("Test email from Wizarr"), "email/test", {}
        )
    with smtp.Mailer() as mailer:
        return mailer.send(server, message)


# ─── The message ─────────────────────────────────────────────────────────


def _one_line(text: str | None) -> str:
    return " ".join((text or "").split())


def _safe_name(username: str) -> str:
    """*username*, or nothing when it can be a message or a link.

    The guest chooses this name, and also the address that gets the email. So
    it has no space and no dot, and it is short.
    """
    return username if re.fullmatch(r"[\w'-]{1,32}", username) else ""


def _headline(event: str, *, plex: bool) -> str:
    """The subject. *plex*: Wizarr ends the access, and the Plex account stays."""
    if event == "activated":
        return _("Your account is now active")
    if event == "expired":
        return _("Your access has expired") if plex else _("Your account has expired")
    if plex:
        return _("Your access has been removed")
    return _("Your account has been deleted")


def _event_content(event: str, accounts: list[Account], servers: str) -> dict[str, str]:
    """The texts of an event."""
    plex = any(account.server_type == "plex" for account in accounts)
    if event == "activated":
        summary = _("Your access to {server} has been activated.")
        note = _("You can now sign in and start using your media access.")
    elif event == "expired":
        summary = _("Your access to {server} has expired.")
        actions = {account.expiry_action for account in accounts}
        if plex:
            note = _(
                "Your access has reached its end date. Your own Plex account does not change."
            )
        elif len(actions) == 1:
            note = _(
                "Your access has reached its end date and your account has been {action}."
            ).format(action=_("disabled") if actions == {"disabled"} else _("deleted"))
        else:
            note = _("Your access has reached its end date.")
    else:
        summary = _("Your access to {server} has been removed.")
        if plex:
            note = _(
                "Your own Plex account does not change. If you believe this was a mistake, please contact your administrator."
            )
        else:
            note = _(
                "Your account has been removed. If you believe this was a mistake, please contact your administrator."
            )
    return {
        "status": event,
        "headline": _headline(event, plex=plex),
        "summary": summary.format(server=servers),
        "note": note,
    }


def _guest_message(
    settings: dict[str, Any], event: str, accounts: list[Account]
) -> EmailMessage:
    names = list(dict.fromkeys(account.server_name for account in accounts))
    servers = format_list(names, locale=get_locale() or "en")
    content = _event_content(event, accounts, servers)
    return _message(
        settings,
        accounts[0].address,
        _("{headline} · {server}").format(headline=content["headline"], server=servers),
        "email/user_lifecycle",
        {
            "content": content,
            "address": accounts[0].address,
            "username": _safe_name(accounts[0].username),
            "accounts": [
                {
                    "username": _safe_name(account.username),
                    "server_name": account.server_name,
                    "server_type": account.server_type,
                    "server_url": account.server_url,
                    "expires": account.expires,
                }
                for account in accounts
            ],
        },
    )


class InlineImages:
    """The images of one email.

    A template calls this with the name of a static file and gets the ``cid:``
    URL for ``src``. The message then carries each file that the template used:
    mail clients block remote images, and Wizarr often has no public address.
    """

    def __init__(self) -> None:
        self._files: dict[str, str] = {}

    def __call__(self, filename: str) -> str:
        content_id = f"{Path(filename).stem}@wizarr"
        self._files[content_id] = filename
        return f"cid:{content_id}"

    def attach_to(self, html: EmailMessage) -> None:
        # "multipart/related", not "multipart/mixed": then some clients, for
        # example Apple Mail, also list the images as files under the text.
        folder = Path(current_app.static_folder or "")
        for content_id, filename in self._files.items():
            html.add_related(
                (folder / filename).read_bytes(),
                "image",
                "png",
                cid=f"<{content_id}>",
                filename=Path(filename).name,
                disposition="inline",
            )


def _render(template: str, context: dict[str, Any]) -> str:
    """Render an email template.

    This does not use ``render_template``: its context processors are for pages
    and can need a request, but the emails go out without one.
    """
    return current_app.jinja_env.get_template(template).render(**context)


def _message(
    settings: dict[str, Any],
    to: str,
    subject: str,
    template: str,
    context: dict[str, Any],
) -> EmailMessage:
    """Make the email of ``<template>.html`` and ``<template>.txt``.

    The caller sets the language with ``force_locale``.
    """
    now = datetime.now(UTC)
    locale = get_locale()
    images = InlineImages()
    context = {
        **context,
        "sent_at": now,
        "html_lang": str(locale or "en").replace("_", "-"),
        "html_dir": locale.text_direction if locale else "ltr",
        "inline_image": images,
    }
    sender = settings["smtp_from_address"]

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = Address(_one_line(settings["smtp_from_name"]), addr_spec=sender)
    message["To"] = Address(addr_spec=to)
    message["Date"] = format_datetime(now)
    message["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2])
    # A mailbox does not answer such an email with "I am on holiday".
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(_render(f"{template}.txt", context))
    message.add_alternative(_render(f"{template}.html", context), subtype="html")
    _text, html = message.iter_parts()
    images.attach_to(html)
    return message

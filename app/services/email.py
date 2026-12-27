from __future__ import annotations

import logging
from datetime import UTC, datetime
from email.mime.base import MIMEBase
from pathlib import Path
from threading import Lock
from typing import Any

from flask import current_app
from flask_babel import force_locale, get_locale
from flask_babel import gettext as _
from flask_mail import Attachment, Mail, Message

from app.config import load_secrets, save_secrets
from app.extensions import _normalize_locale, db
from app.models import Settings, User
from app.utils.urls import http_url

SMTP_PASSWORD_KEY_NAME = "smtp_password"  # noqa: S105
SMTP_BOOLEAN_KEYS = {"smtp_enabled", "smtp_use_tls", "smtp_use_ssl"}
_MAIL_SEND_LOCK = Lock()
SMTP_SETTING_DEFAULTS: dict[str, Any] = {
    "smtp_enabled": False,
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_username": "",
    "smtp_from_address": "",
    "smtp_from_name": "Wizarr",
    "smtp_use_tls": True,
    "smtp_use_ssl": False,
    "smtp_language": "en",
}
SMTP_SETTING_KEYS = tuple(SMTP_SETTING_DEFAULTS)


def _coerce_bool(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _coerce_port(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 587


def get_smtp_settings(*, include_password: bool = True) -> dict[str, Any]:
    settings = SMTP_SETTING_DEFAULTS.copy()
    rows = Settings.query.filter(Settings.key.in_(SMTP_SETTING_KEYS)).all()
    for row in rows:
        if row.key in SMTP_BOOLEAN_KEYS:
            settings[row.key] = _coerce_bool(row.value)
        elif row.key == "smtp_port":
            settings[row.key] = _coerce_port(row.value)
        elif row.key == "smtp_language":
            settings[row.key] = _normalize_locale(row.value) or current_app.config.get(
                "BABEL_DEFAULT_LOCALE", "en"
            )
        else:
            settings[row.key] = row.value or SMTP_SETTING_DEFAULTS.get(row.key, "")

    if include_password:
        settings["smtp_password"] = load_secrets().get(SMTP_PASSWORD_KEY_NAME, "")

    return settings


def save_smtp_settings(data: dict[str, Any]) -> None:
    password = data.pop("smtp_password", None)

    try:
        for key, value in data.items():
            if key not in SMTP_SETTING_KEYS:
                continue

            if key in SMTP_BOOLEAN_KEYS:
                value = "true" if bool(value) else "false"
            elif key == "smtp_port":
                value = str(_coerce_port(value))
            elif key == "smtp_language":
                value = _normalize_locale(value) or current_app.config.get(
                    "BABEL_DEFAULT_LOCALE", "en"
                )
            elif value is None:
                value = ""
            else:
                value = str(value)

            setting = Settings.query.filter_by(key=key).first()
            if setting:
                setting.value = value
            else:
                db.session.add(Settings(key=key, value=value))

        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    if password is not None and password:
        secrets = load_secrets()
        secrets[SMTP_PASSWORD_KEY_NAME] = password
        save_secrets(secrets)


def _mail_enabled(settings: dict[str, Any]) -> bool:
    return bool(
        settings.get("smtp_enabled")
        and settings.get("smtp_host")
        and settings.get("smtp_from_address")
    )


def _apply_mail_config(settings: dict[str, Any]) -> Mail:
    app = current_app._get_current_object()
    app.config.update(
        MAIL_SERVER=settings["smtp_host"],
        MAIL_PORT=settings["smtp_port"],
        MAIL_USERNAME=settings.get("smtp_username") or None,
        MAIL_PASSWORD=settings.get("smtp_password") or None,
        MAIL_USE_TLS=bool(settings.get("smtp_use_tls")),
        MAIL_USE_SSL=bool(settings.get("smtp_use_ssl")),
        MAIL_DEFAULT_SENDER=(
            settings.get("smtp_from_name") or "Wizarr",
            settings["smtp_from_address"],
        ),
        MAIL_SUPPRESS_SEND=app.config.get("TESTING", False),
    )
    return Mail(app)


def _normalize_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _event_content(
    event_type: str, server_name: str, action_label: str | None
) -> dict[str, str]:
    """Return the texts of an event, and the status that its image shows."""
    if event_type == "activated":
        return {
            "status": "activated",
            "headline": _("Your account is now active"),
            "summary": _("Your access to {server} has been activated.").format(
                server=server_name
            ),
            "note": _("You can now sign in and start using your media access."),
        }
    if event_type == "expired":
        return {
            "status": "expired",
            "headline": _("Your account has expired"),
            "summary": _("Your access to {server} has expired.").format(
                server=server_name
            ),
            "note": _(
                "Your invitation has reached its end date and your account has been {action}."
            ).format(action=action_label),
        }
    return {
        "status": "deleted",
        "headline": _("Your account has been deleted"),
        "summary": _("Your access to {server} has been removed.").format(
            server=server_name
        ),
        "note": _(
            "Your account has been removed. If you believe this was a mistake, please contact your administrator."
        ),
    }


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

    def attachments(self) -> list[Attachment]:
        folder = Path(current_app.static_folder or "")
        return [
            Attachment(
                filename=Path(filename).name,
                content_type="image/png",
                data=(folder / filename).read_bytes(),
                disposition="inline",
                headers={"Content-ID": f"<{content_id}>"},
            )
            for content_id, filename in self._files.items()
        ]


class EmailMessage(Message):
    """A message whose attachments are the images of its HTML part."""

    def _message(self) -> MIMEBase:
        message = super()._message()
        # Flask-Mail makes "multipart/mixed": then some clients, for example
        # Apple Mail, also list the images as files under the text.
        message.set_type("multipart/related")
        return message


def _render(template: str, **context: Any) -> str:
    """Render an email template.

    This does not use ``render_template``: its context processors are for pages
    and can need a request, but the expiry job sends its emails without one.
    """
    return current_app.jinja_env.get_template(template).render(**context)


def send_user_lifecycle_email(
    user: User,
    *,
    event_type: str,
    server_name: str | None = None,
    expires_at: datetime | None = None,
    action_label: str | None = None,
) -> bool:
    if not user.email:
        return False

    settings = get_smtp_settings(include_password=True)
    if not _mail_enabled(settings):
        return False

    locale = settings.get("smtp_language", "en")
    resolved_server_name = server_name or (
        user.server.name
        if user.server
        else (current_app.config.get("SERVER_NAME") or "Wizarr")
    )
    expires_at = _normalize_datetime(expires_at or user.expires)

    try:
        with force_locale(locale):
            active_locale = get_locale()
            if event_type == "expired" and not action_label:
                action_label = _("deleted")
            elif action_label == "disabled":
                action_label = _("disabled")
            elif action_label == "deleted":
                action_label = _("deleted")
            content = _event_content(event_type, resolved_server_name, action_label)
            images = InlineImages()
            context = {
                "content": content,
                "user": user,
                "server_name": resolved_server_name,
                "server_type": getattr(user.server, "server_type", None),
                "server_url": http_url(getattr(user.server, "external_url", None)),
                "expires_at": expires_at,
                "sent_at": datetime.now(UTC),
                "html_lang": str(active_locale).replace("_", "-")
                if active_locale
                else "en",
                "html_dir": active_locale.text_direction if active_locale else "ltr",
                "inline_image": images,
            }
            html_body = _render("email/user_lifecycle.html", **context)
            text_body = _render("email/user_lifecycle.txt", **context)
            subject = _("{headline} · {server}").format(
                headline=content["headline"], server=resolved_server_name
            )

        with _MAIL_SEND_LOCK:
            app = current_app._get_current_object()
            mail_keys = [
                "MAIL_SERVER",
                "MAIL_PORT",
                "MAIL_USERNAME",
                "MAIL_PASSWORD",
                "MAIL_USE_TLS",
                "MAIL_USE_SSL",
                "MAIL_DEFAULT_SENDER",
                "MAIL_SUPPRESS_SEND",
            ]
            old_config = {key: app.config.get(key) for key in mail_keys}

            try:
                mail = _apply_mail_config(settings)
                message = EmailMessage(
                    subject=subject,
                    recipients=[user.email],
                    body=text_body,
                    html=html_body,
                    attachments=images.attachments(),
                )
                mail.send(message)
            finally:
                app.config.update(old_config)
    except Exception as exc:
        logging.warning("Failed to send lifecycle email for user %s: %s", user.id, exc)
        return False

    logging.info("Lifecycle email '%s' sent to %s", event_type, user.email)
    return True

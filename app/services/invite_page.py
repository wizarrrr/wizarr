"""The words of the invite page that an admin can choose in Settings > General."""

from typing import Any

from flask_babel import gettext as _

from app.models import Settings

WELCOME_MAX_LENGTH = 200


def parse_welcome_message(value: Any) -> Any:
    """The message without the white space around it.

    A browser sends two characters for each line end of a text area.
    """
    return value.replace("\r\n", "\n").strip() if isinstance(value, str) else value


def invite_tagline() -> str:
    """The text under the title: the welcome message, or the default text.

    It is plain text. The template escapes it.
    """
    row = Settings.query.filter_by(key="welcome_message").first()
    return (row.value if row else None) or _("Set up your account to get started.")

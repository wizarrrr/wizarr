"""The words of the invite page that an admin can choose in Settings > General."""

from typing import Any

from flask_babel import gettext as _

from app.models import Settings
from app.services.server_name_resolver import custom_display_name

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


def plex_product() -> str | None:
    """The name for the Plex sign-in page of a guest, or None for "Wizarr".

    Plex removes each character above U+FFFF, for example an emoji. When
    nothing is left, its page shows no name. So a name is sent only when a
    letter or a digit of it stays.
    """
    name = custom_display_name() or ""
    return name if any(c.isalnum() and c <= "\uffff" for c in name) else None

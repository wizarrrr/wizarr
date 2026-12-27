"""The characters that the password of a guest needs.

The join form asks for an uppercase letter, a lowercase letter and a number.
Some media servers also refuse a password without a special character
(``MediaClient.password_needs_special``).
"""

import re
import secrets
import string
from collections.abc import Iterable

from flask_babel import gettext as _

from app.models import MediaServer
from app.services.media.client_base import CLIENTS

CHARACTERS_PATTERN = r"^(?=.*[a-z])(?=.*[A-Z])(?=.*\d).+$"

_GENERATED_LENGTH = 16
_LETTERS_AND_DIGITS = string.ascii_letters + string.digits
_GENERATED_SPECIAL = "!#%*+-.:=?@_"


def special_needed(servers: Iterable[MediaServer | None]) -> bool:
    """True when one of *servers* refuses a password without a special character."""
    client_classes = [CLIENTS.get(server.server_type) for server in servers if server]
    return any(cls is not None and cls.password_needs_special for cls in client_classes)


def has_special_character(password: str) -> bool:
    """True for a character that is not a letter, a space or a digit from 0 to 9.

    Letters of all alphabets count as letters, also with an accent.
    """
    return any(
        not (character.isalpha() or character.isspace() or character in string.digits)
        for character in password
    )


def is_complete(password: str) -> bool:
    """True when *password* has all the characters, also a special one."""
    return bool(re.match(CHARACTERS_PATTERN, password)) and has_special_character(
        password
    )


def special_message() -> str:
    """The error for a password that is not complete (``is_complete``)."""
    return _(
        "Password must contain at least one uppercase letter, one lowercase letter, "
        "one number, and one special character."
    )


def generate_password(*, special: bool) -> str:
    """Return a random password. With *special* it is complete."""
    characters = _LETTERS_AND_DIGITS + (_GENERATED_SPECIAL if special else "")
    while True:
        password = "".join(
            secrets.choice(characters) for _number in range(_GENERATED_LENGTH)
        )
        if not special or is_complete(password):
            return password

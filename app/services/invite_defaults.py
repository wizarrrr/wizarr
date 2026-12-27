"""The values that the create-invite sheet starts with (#1260).

An admin sets the defaults in Settings > General. They fill only the sheet:
the API and create_invite() do not read them, so a call without a field keeps
its meaning.
"""

import contextlib
from typing import Any

from flask_babel import gettext as _

from app.models import Settings
from app.services.invites import parse_max_people

EXPIRES = ("day", "week", "month", "never")
# One person, a number of people (max_people), or no limit.
PEOPLE = ("one", "number", "unlimited")
MAX_DURATION = 999
START_MAX_PEOPLE = "5"


def parse_duration(value: Any) -> str:
    """The days of access as a text: "" for no limit, or "1" to "999"."""
    text = str(value or "").strip()
    if not text:
        return ""
    if text.isdecimal() and len(text) <= 3 and int(text) >= 1:
        return str(int(text))
    raise ValueError(
        _(
            "Enter a number of days from 1 to %(max)d, or leave the field empty.",
            max=MAX_DURATION,
        )
    )


def parse_default_max_people(value: Any) -> str:
    """The number of people as a text. An empty value is not a number."""
    number = parse_max_people(value)
    # Give the message for a wrong number.
    return str(number or parse_max_people("0"))


def sheet_values() -> dict[str, Any]:
    """The values that the sheet starts with.

    ``advanced`` tells if a value under Advanced Options is not the usual one,
    so that the sheet shows these options.
    """
    names = ("expires", "duration", "people", "max_people")
    stored = {
        row.key.removeprefix("invite_default_"): row.value
        for row in Settings.query.filter(
            Settings.key.in_([f"invite_default_{name}" for name in names])
        )
    }
    people = _one_of(PEOPLE, stored.get("people"))
    # A wrong row in the database must not stop the sheet.
    duration, max_people = "", START_MAX_PEOPLE
    with contextlib.suppress(ValueError):
        duration = parse_duration(stored.get("duration"))
    with contextlib.suppress(ValueError):
        max_people = parse_default_max_people(stored.get("max_people"))
    return {
        "expires": _one_of(EXPIRES, stored.get("expires")),
        "duration": duration,
        "people": people,
        "max_people": max_people,
        "advanced": bool(duration) or people != "one",
    }


def _one_of(choices: tuple[str, ...], value: str | None) -> str:
    return value if value in choices else choices[0]

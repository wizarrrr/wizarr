"""The texts of an invitation: a label for the admins, and a name and a
message that the wizard steps can show to the guest."""

from typing import Any

from flask_babel import gettext as _

# The length of the columns of Invitation.
MAX_LENGTH = {"label": 100, "guest_name": 100, "guest_message": 1000}


def invite_texts(form: Any) -> dict[str, str | None]:
    """The columns of a new invitation from *form*, a form or a dict.

    Spaces around a text go away, and an empty text is None. Raise
    ``ValueError`` with a message for the admin when a value is not a text or
    is too long.
    """
    return {name: _text(name, form.get(name)) for name in MAX_LENGTH}


def _text(name: str, value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        # A browser sends two characters for each line end of a text area.
        value = value.replace("\r\n", "\n").strip()
        if len(value) <= MAX_LENGTH[name]:
            return value or None
    field = {
        "label": _("Label"),
        "guest_name": _("Name of the guest"),
        "guest_message": _("Message for the guest"),
    }[name]
    raise ValueError(
        _(
            "%(field)s: use a text of %(max)d characters or fewer.",
            field=field,
            max=MAX_LENGTH[name],
        )
    )

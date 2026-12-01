"""The Plex sign-in of an invitation, as this browser's session records it.

POST /join shares the Plex servers of the invitation with the Plex account of
the invitee and records the Plex user here. The steps that make the accounts
on the other servers of a mixed invitation read this record, so they make
accounts only for the person who signed in to Plex in this browser.
"""

from typing import Any, cast

from flask import session

from app.extensions import db
from app.models import Invitation, User

SESSION_KEY = "invite_plex_user"


def record(code: str, user: User) -> None:
    """Record that this browser signed in to Plex as *user* for this invitation."""
    session[SESSION_KEY] = {
        "code": code,
        "user_id": user.id,
        "username": user.username,
        "email": user.email,
    }


def forget() -> None:
    session.pop(SESSION_KEY, None)


def flag(name: str) -> bool:
    """Return a flag that a later step stored with the record."""
    joined = session.get(SESSION_KEY)
    return isinstance(joined, dict) and bool(joined.get(name))


def set_flag(name: str, value: bool) -> None:
    joined = session.get(SESSION_KEY)
    if isinstance(joined, dict):
        session[SESSION_KEY] = {**joined, name: value}


def recorded_user(invitation: Invitation) -> User | None:
    """Return the Plex user of this browser for this invitation, or None.

    The id, the username and the email must all match the User row, so that
    the record names the same person also after rows are deleted and added.
    """
    joined = session.get(SESSION_KEY)
    if not isinstance(joined, dict):
        return None
    code = joined.get("code")
    if not isinstance(code, str) or code.lower() != invitation.code.lower():
        return None

    user_id = joined.get("user_id")
    user = db.session.get(User, user_id) if isinstance(user_id, int) else None
    invited = cast(Any, invitation.servers)
    plex_server_ids = {s.id for s in invited if s.server_type == "plex"}
    if (
        user is None
        or user.server_id not in plex_server_ids
        or (user.code or "").lower() != invitation.code.lower()
        or user.username != joined.get("username")
        or user.email != joined.get("email")
    ):
        return None
    return user

"""Guests that a CWNG service token cannot see.

The token lists and deletes ordinary readers only. An account that later
gets upload, edit, delete or admin rights disappears from that list, and a
delete of it answers 404. Wizarr keeps the guest and records them here so
the Needs you card can tell the admin. The Settings row avoids a schema
change.
"""

from __future__ import annotations

import json
import logging

from app.extensions import db
from app.models import Settings, User

SETTING_KEY = "cwng_unseen_guests"


def _load() -> list[dict]:
    row = Settings.query.filter_by(key=SETTING_KEY).first()
    if row is None or not row.value:
        return []
    try:
        data = json.loads(row.value)
    except ValueError:
        logging.warning("CWNG unseen-guest setting is not valid JSON")
        return []
    return data if isinstance(data, list) else []


def _save(entries: list[dict], *, commit: bool = True) -> None:
    row = Settings.query.filter_by(key=SETTING_KEY).first()
    if not entries:
        if row is not None:
            db.session.delete(row)
    elif row is None:
        db.session.add(Settings(key=SETTING_KEY, value=json.dumps(entries)))
    else:
        row.value = json.dumps(entries)
    if commit:
        db.session.commit()


def remember(users: list[User]) -> None:
    """Record these guests until a later sync can see them again."""
    if not users:
        return
    by_id = {entry.get("user_id"): entry for entry in _load() if entry.get("user_id")}
    for user in users:
        by_id[user.id] = {
            "user_id": user.id,
            "server_id": user.server_id,
            "username": user.username,
            "token": user.token,
        }
        logging.warning(
            "CWNG: keeping guest %s (%s); the service token cannot see this "
            "account. It may have upload, edit, delete or admin rights, or "
            "it may already be gone. Check CWNG.",
            user.username,
            user.id,
        )
    _save(list(by_id.values()))


def forget_visible(server_id: int, tokens: set[str]) -> None:
    """Drop guests of *server_id* that the token can see again."""
    entries = _load()
    kept = [
        entry
        for entry in entries
        if not (
            entry.get("server_id") == server_id and str(entry.get("token")) in tokens
        )
    ]
    if kept != entries:
        _save(kept)


def forget_user(user_id: int) -> None:
    """Drop a guest whose row is deleted. The caller commits both."""
    _forget("user_id", user_id)


def forget_server(server_id: int) -> None:
    """Drop the guests of a deleted server. The caller commits both."""
    _forget("server_id", server_id)


def _forget(field: str, value: int) -> None:
    entries = _load()
    kept = [entry for entry in entries if entry.get(field) != value]
    if kept != entries:
        _save(kept, commit=False)


def _is_entry_of(entry: dict, user: User) -> bool:
    """True when the row is still the account of the entry.

    SQLite can give the id of a deleted row to a new person.
    """
    return (
        user.server is not None
        and user.server.server_type == "cwng"
        and user.server_id == entry.get("server_id")
        and user.token == str(entry.get("token"))
    )


def listed() -> list[dict]:
    """The recorded guests that still have a Wizarr row."""
    live = []
    for entry in _load():
        user_id = entry.get("user_id")
        user = db.session.get(User, user_id) if user_id else None
        if user is None or not _is_entry_of(entry, user):
            continue
        live.append(
            {
                "user_id": user.id,
                "username": user.username,
                "server_id": user.server_id,
            }
        )
    return live

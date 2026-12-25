"""Accounts that an admin removed from Wizarr, but not from the media server.

The user sync adds a row for each account of a media server. Without this
list, an account that the admin removed from Wizarr only would be back after
the next sync.

The list is in one row of ``Settings``, as JSON:
``{"<server id>": ["<key>", ...]}``. A key is the value of the ``_user_key``
column of the client of the server. No function here commits.
"""

import json
import logging
from collections.abc import Iterable

from app.extensions import db
from app.models import Settings

SETTING_KEY = "left_out_accounts"


def _stored() -> dict[str, list[str]]:
    setting = Settings.query.filter_by(key=SETTING_KEY).first()
    if not setting or not setting.value:
        return {}
    try:
        value = json.loads(setting.value)
    except ValueError:
        logging.warning("The setting %s is not valid JSON.", SETTING_KEY)
        return {}
    return value if isinstance(value, dict) else {}


def _store(accounts: dict[str, list[str]]) -> None:
    setting = Settings.query.filter_by(key=SETTING_KEY).first()
    if setting is None:
        setting = Settings(key=SETTING_KEY)
        db.session.add(setting)
    setting.value = json.dumps(accounts)


def keys(server_id: int) -> set[str]:
    """The keys of the accounts of a server that the sync leaves out."""
    return set(_stored().get(str(server_id), ()))


def counts() -> dict[int, int]:
    """The number of left out accounts of each server that has one."""
    return {int(server_id): len(found) for server_id, found in _stored().items()}


def add(server_id: int, key: str | None) -> None:
    """Leave out an account from now on."""
    found = keys(server_id)
    if key and key not in found:
        _store({**_stored(), str(server_id): sorted(found | {key})})


def discard(server_id: int, no_longer: Iterable[str]) -> None:
    """Forget these keys: the sync adds the accounts again, if they exist."""
    found = keys(server_id)
    if found & set(no_longer):
        accounts = _stored()
        left = sorted(found.difference(no_longer))
        if left:
            accounts[str(server_id)] = left
        else:
            del accounts[str(server_id)]
        _store(accounts)


def clear(server_id: int) -> None:
    """Leave out no account of this server any more."""
    discard(server_id, keys(server_id))

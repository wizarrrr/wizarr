"""Accounts that an admin removed from Wizarr, but not from the media server.

The user sync adds a row for each account of a media server. Without this
list, an account that the admin removed from Wizarr only would be back after
the next sync.

The list is in one row of ``Settings``, as JSON:
``{"<server id>": {"<key>": {<entry>}}}``. A key is the value of the
``_user_key`` column of the client of the server. No function here commits.
An entry can have ``ldap_user``, the directory user that the account can need to
sign in, and ``add_again``: the next sync adds the account and drops the entry.
"""

import json
import logging
from collections.abc import Iterable

from app.extensions import db
from app.models import Settings
from app.services.ldap.client import ldap_username

SETTING_KEY = "left_out_accounts"


def _stored() -> dict[str, dict[str, dict]]:
    setting = Settings.query.filter_by(key=SETTING_KEY).first()
    if not setting or not setting.value:
        return {}
    try:
        value = json.loads(setting.value)
    except ValueError:
        logging.warning("The setting %s is not valid JSON.", SETTING_KEY)
        return {}
    accounts = value if isinstance(value, dict) else {}
    # The first form of the list had only the keys.
    return {
        server_id: found if isinstance(found, dict) else {key: {} for key in found}
        for server_id, found in accounts.items()
    }


def _store(accounts: dict[str, dict[str, dict]]) -> None:
    setting = Settings.query.filter_by(key=SETTING_KEY).first()
    if setting is None:
        setting = Settings(key=SETTING_KEY)
        db.session.add(setting)
    setting.value = json.dumps(accounts)


def entries(server_id: int) -> dict[str, dict]:
    """The entries of a server by key, also the ones to add again."""
    return _stored().get(str(server_id), {})


def keys(server_id: int) -> set[str]:
    """The keys of the accounts of a server that the sync leaves out."""
    return {k for k, entry in entries(server_id).items() if not entry.get("add_again")}


def counts() -> dict[int, int]:
    """The number of left out accounts of each server that has one."""
    return {int(server_id): len(keys(int(server_id))) for server_id in _stored()}


def needs_ldap_user(username: str) -> bool:
    """True when a left out account can need this directory user."""
    name = ldap_username(username)
    servers = _stored().values()
    return any(e.get("ldap_user") == name for found in servers for e in found.values())


def add(server_id: int, key: str | None, ldap_user: str | None = None) -> None:
    """Leave out an account from now on."""
    if key:
        accounts = _stored()
        entry = {"ldap_user": ldap_username(ldap_user)} if ldap_user else {}
        accounts.setdefault(str(server_id), {})[key] = entry
        _store(accounts)


def add_again(server_id: int) -> None:
    """Let the next sync add the accounts of this server again."""
    accounts = _stored()
    for entry in accounts.get(str(server_id), {}).values():
        entry["add_again"] = True
    _store(accounts)


def discard(server_id: int, no_longer: Iterable[str]) -> dict[str, dict]:
    """Forget these keys, and return their entries."""
    accounts = _stored()
    found = accounts.get(str(server_id), {})
    gone = {key: found.pop(key) for key in set(no_longer) if key in found}
    if gone:
        if not found:
            del accounts[str(server_id)]
        _store(accounts)
    return gone


def clear(server_id: int) -> None:
    """Leave out no account of this server any more."""
    discard(server_id, entries(server_id))

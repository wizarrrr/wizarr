"""Find the admin account of a sign-in.

Two names that look the same are one admin: "Admin", "admin", "admin " and a
fullwidth "ａｄｍｉｎ" are one account. Wizarr stores a name in its NFKC form
without outer spaces (normalized) and compares names in that form, case
folded (_folded). The username column has no case-insensitive collation, and
SQLite lower() changes only ASCII letters, so the comparison is in Python. An
install has few admin accounts.

An install can have more than one account for one identity: the same name in
another letter case, or the same LDAP entry. pick() selects one of them in a
fixed order and logs their ids. The dashboard lists them (duplicate_groups),
so that an admin can delete the accounts that are not in use.
"""

import logging
import unicodedata
from collections import defaultdict
from datetime import datetime

from app.extensions import db
from app.models import AdminAccount, WebAuthnCredential

logger = logging.getLogger(__name__)


def normalized(name: str | None) -> str:
    """The form in which Wizarr stores an admin name: NFKC, no outer spaces."""
    return unicodedata.normalize("NFKC", name or "").strip()


def _folded(value: str | None) -> str | None:
    """The form in which Wizarr compares admin names and DNs."""
    folded = unicodedata.normalize("NFKC", normalized(value).casefold())
    return folded or None


def identity_key(username: str | None) -> str:
    """The typed username in the form of the comparison, for rate limits."""
    return _folded(username) or ""


def same_name(first: str | None, second: str | None) -> bool:
    """True when the two names are one admin name."""
    return _folded(first) == _folded(second)


def accounts_named(*usernames: str | None) -> list[AdminAccount]:
    """The admin accounts with one of these usernames, in any form."""
    names = {_folded(name) for name in usernames if _folded(name)}
    return [a for a in AdminAccount.query.all() if _folded(a.username) in names]


def account_named(username: str | None) -> AdminAccount | None:
    """The admin account of a username, in any form.

    An account with the exact name comes first: each duplicate keeps its own
    password. A sign-in to a duplicate also logs the warning of pick().
    """
    accounts = accounts_named(username)
    exact = [a for a in accounts if a.username == normalized(username)]
    return pick(accounts, username, prefer=exact[0] if exact else None)


def accounts_of_directory_user(dn: str, *usernames: str | None) -> list[AdminAccount]:
    """The admin accounts linked to the directory entry *dn* or named as it.

    A DN does not depend on letter case.
    """
    names = {_folded(name) for name in usernames if _folded(name)}
    return [
        a
        for a in AdminAccount.query.all()
        if _folded(a.external_id) == _folded(dn) or _folded(a.username) in names
    ]


def duplicate_groups() -> list[list[AdminAccount]]:
    """The groups of admin accounts that are one identity.

    Accounts with one name (in the form of the comparison) or one DN are in
    one group. Only groups with more than one account are returned.
    """
    accounts = AdminAccount.query.order_by(AdminAccount.id).all()
    parent = {a.id: a.id for a in accounts}

    def root(account_id: int) -> int:
        while parent[account_id] != account_id:
            account_id = parent[account_id]
        return account_id

    first_with: dict[tuple, int] = {}
    for account in accounts:
        for key in (
            ("name", _folded(account.username)),
            ("dn", _folded(account.external_id)),
        ):
            if key[1] is None:
                continue
            if key in first_with:
                parent[root(account.id)] = root(first_with[key])
            else:
                first_with[key] = account.id

    groups: dict[int, list[AdminAccount]] = defaultdict(list)
    for account in accounts:
        groups[root(account.id)].append(account)
    return [group for group in groups.values() if len(group) > 1]


def _created(account: AdminAccount) -> datetime:
    # SQLite gives dates without a time zone, a new object can have one.
    return account.created_at.replace(tzinfo=None)


def pick(
    accounts: list[AdminAccount],
    identity: str | None,
    prefer: AdminAccount | None = None,
) -> AdminAccount | None:
    """Return *prefer*, else the account with a passkey, else the oldest.

    Without *prefer*, the account with a passkey comes first: of the accounts
    of one identity, the sign-in uses the one that needs the passkey step.
    Logs a warning for more than one account.
    """
    if len(accounts) <= 1:
        return accounts[0] if accounts else None
    ids = [a.id for a in accounts]
    with_passkey = {
        account_id
        for (account_id,) in db.session.query(WebAuthnCredential.admin_account_id)
        .filter(WebAuthnCredential.admin_account_id.in_(ids))
        .distinct()
    }
    chosen = prefer or min(
        accounts, key=lambda a: (a.id not in with_passkey, _created(a), a.id)
    )
    logger.warning(
        "Admin accounts %s are one sign-in identity (%r). Wizarr uses account "
        "%s. Remove the other accounts in Settings > Admins.",
        sorted(ids),
        identity,
        chosen.id,
    )
    return chosen

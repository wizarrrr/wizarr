"""Session state of a passkey second-factor sign-in.

For an admin account with a passkey, the correct password starts the sign-in:
the session keeps the account id for a short time. A verified passkey
assertion for that same account adds a one-time proof. /complete-2fa signs
the admin in only when both are present and fresh, and removes both.
"""

import time

from flask import session

PENDING_USER_KEY = "pending_2fa_user_id"
PENDING_REMEMBER_KEY = "pending_2fa_remember"
PENDING_AT_KEY = "pending_2fa_at"
VERIFIED_KEY = "webauthn_2fa_verified"

# Time from the password check to the end of the passkey step.
PENDING_MAX_AGE = 300  # seconds
# Time from the verified passkey assertion to /complete-2fa.
VERIFIED_MAX_AGE = 120  # seconds


def _is_fresh(timestamp, max_age: int) -> bool:
    if not isinstance(timestamp, (int, float)):
        return False
    return 0 <= time.time() - timestamp <= max_age


def start(user_id: int, remember: bool) -> None:
    """Start a 2FA sign-in for this account after its password check.

    The session gets a new id and a new CSRF token (renew_session). The
    passkey step and /complete-2fa then use the new id.
    """
    from .sessions import renew_session

    clear()
    session[PENDING_USER_KEY] = user_id
    session[PENDING_REMEMBER_KEY] = remember
    session[PENDING_AT_KEY] = time.time()
    renew_session()


def pending_user_id() -> int | None:
    """Return the account that waits for its passkey, or None.

    Removes the 2FA state when it is too old.
    """
    user_id = session.get(PENDING_USER_KEY)
    if user_id is None:
        return None
    if not _is_fresh(session.get(PENDING_AT_KEY), PENDING_MAX_AGE):
        clear()
        return None
    return user_id


def mark_verified(user_id: int) -> None:
    """Record a verified passkey assertion for the pending account."""
    session[VERIFIED_KEY] = {"user_id": user_id, "at": time.time()}


def consume() -> tuple[int | None, bool]:
    """Remove the 2FA state and return ``(account id, remember)``.

    The account id is None unless the session holds a fresh pending sign-in
    and a fresh passkey proof for that same account.
    """
    user_id = pending_user_id()
    remember = bool(session.get(PENDING_REMEMBER_KEY, False))
    proof = session.get(VERIFIED_KEY)
    clear()

    if user_id is None or not isinstance(proof, dict):
        return None, False
    if proof.get("user_id") != user_id:
        return None, False
    if not _is_fresh(proof.get("at"), VERIFIED_MAX_AGE):
        return None, False
    return user_id, remember


def clear() -> None:
    """Remove all 2FA state from the session."""
    for key in (PENDING_USER_KEY, PENDING_REMEMBER_KEY, PENDING_AT_KEY, VERIFIED_KEY):
        session.pop(key, None)

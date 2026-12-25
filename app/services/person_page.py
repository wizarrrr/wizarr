"""The data of the admin person page (GET /user/<id>, admin/user.html).

The page joins what the user details, edit and nickname modals showed: the
accounts of the person on each server, their permissions and libraries, the
expiry, the notes, the invitation, and the recent activity. It reads only
the database (no media server call), so the GET does not change data.
"""

from __future__ import annotations

import datetime

from app.extensions import db
from app.models import ActivitySession, Invitation, Library, User
from app.services.expiry import can_enable
from app.services.user_email import current_email, editable_email_accounts

# Days before the expiry that make a person "expiring soon".
EXPIRING_SOON = datetime.timedelta(days=7)
RECENT_ACTIVITY_LIMIT = 6
# Server types that the permission switches support.
PERMISSION_TYPES = ("plex", "jellyfin", "emby", "audiobookshelf", "cwng")
# Server types whose person card can send a password-reset link.
RESET_TYPES = ("jellyfin", "cwng")


def _naive(value: datetime.datetime | None) -> datetime.datetime | None:
    return value.replace(tzinfo=None) if value and value.tzinfo else value


def display_name(user: User) -> str:
    identity = user.identity
    if identity and identity.nickname:
        return identity.nickname
    return user.username


def status(accounts: list[User], now: datetime.datetime) -> str:
    """ "disabled", "expired", "expiring" or "active" for the person."""
    if accounts and all(a.is_disabled for a in accounts):
        return "disabled"
    dates = [_naive(a.expires) for a in accounts if a.expires and not a.is_disabled]
    if not dates:
        return "active"
    earliest = min(dates)
    if earliest <= now:
        return "expired"
    if earliest <= now + EXPIRING_SOON:
        return "expiring"
    return "active"


def _libraries(accounts: list[User]) -> dict[int, dict]:
    server_ids = {a.server_id for a in accounts if a.server_id}
    by_server: dict[int, list[Library]] = {sid: [] for sid in server_ids}
    if server_ids:
        rows = (
            Library.query.filter(
                Library.server_id.in_(server_ids), Library.enabled.is_(True)
            )
            .order_by(Library.name)
            .all()
        )
        for library in rows:
            by_server[library.server_id].append(library)
    return {
        a.id: {
            "libraries": by_server.get(a.server_id, []) if a.server_id else [],
            "accessible_libraries": a.get_accessible_libraries() or [],
        }
        for a in accounts
    }


def _recent_activity(accounts: list[User], identity_id: int | None) -> list[dict]:
    from app.services.image_proxy import ImageProxyService

    match = ActivitySession.wizarr_user_id.in_([a.id for a in accounts])
    if identity_id:
        match = db.or_(match, ActivitySession.wizarr_identity_id == identity_id)
    sessions = (
        ActivitySession.query.filter(match)
        .order_by(ActivitySession.started_at.desc())
        .limit(RECENT_ACTIVITY_LIMIT)
        .all()
    )
    items = []
    for session in sessions:
        poster = session.thumbnail_url or session.artwork_url
        items.append(
            {
                "session": session,
                "poster_token": ImageProxyService.generate_token(
                    poster, session.server_id
                )
                if poster
                else None,
            }
        )
    return items


def _navidrome_reset_account(accounts: list[User]) -> User | None:
    """The Navidrome account that can get a reset link, if Jellyfin has none.

    #1575 prefers Jellyfin when the person has both. Wizarr never changes a
    Navidrome administrator, so that account gets no button.
    """
    if any(a.server and a.server.server_type == "jellyfin" for a in accounts):
        return None
    for account in accounts:
        if (
            account.server
            and account.server.server_type == "navidrome"
            and not account.is_admin
        ):
            return account
    return None


def context(user: User) -> dict:
    """The template context of admin/user.html for *user*."""
    now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    if user.identity_id:
        accounts = User.query.filter_by(identity_id=user.identity_id).all()
    else:
        accounts = [user]

    code = next(
        (a.code for a in accounts if a.code and a.code not in ("None", "empty")),
        None,
    )
    invitation = Invitation.query.filter_by(code=code).first() if code else None
    recent = _recent_activity(accounts, user.identity_id)
    watching = next(
        (item["session"] for item in recent if item["session"].active), None
    )
    joined = user.identity.created_at if user.identity else None
    expiries = [a.expires for a in accounts if a.expires]
    reset_accounts = sorted(
        (a for a in accounts if a.server and a.server.server_type in RESET_TYPES),
        key=lambda a: 0 if a.server.server_type == "jellyfin" else 1,
    )
    navidrome = _navidrome_reset_account(accounts)
    if navidrome is not None:
        reset_accounts.append(navidrome)

    return {
        "user": user,
        "related_users": accounts,
        "display_name": display_name(user),
        "status": status(accounts, now),
        "earliest_expires": min(expiries) if expiries else None,
        "user_libraries_map": _libraries(accounts),
        "email_editable": bool(editable_email_accounts(user)),
        "email_value": current_email(user),
        "invite_code": code,
        "invitation": invitation,
        "join_date": joined or user.created_at,
        "recent_activity": recent,
        "watching": watching,
        "reset_accounts": reset_accounts,
        "reset_account": reset_accounts[0] if reset_accounts else None,
        "permission_types": PERMISSION_TYPES,
        "can_enable": can_enable,
    }

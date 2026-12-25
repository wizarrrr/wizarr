"""The items of the "Needs you" card on the admin Home page.

Each item is something that the admin must look at: the setup wizard while
no media server exists, a server that fails its connection check, users whose access ends soon, invitations that end soon
without use, duplicate admin accounts and an available update. The data
comes from what the app already knows (the cached server health, the
database and the update manifest). The proxy notice comes from the context
processors of ``app.security``, so the template shows it.
"""

from __future__ import annotations

import datetime
import os
from dataclasses import dataclass, field

from app.extensions import db
from app.models import Invitation, MediaServer, invitation_places
from app.services import admin_identity
from app.services.expiry import get_expiring_this_week_users
from app.services.update_check import check_update_available

# Unused invitations that end within this time are "ending soon".
INVITES_ENDING_WINDOW = datetime.timedelta(hours=48)
# Unused invitations that ended within this time are "expired recently".
INVITES_EXPIRED_WINDOW = datetime.timedelta(days=7)


@dataclass
class NeedsYou:
    finish_setup: bool = False
    offline_servers: list[dict] = field(default_factory=list)
    expiring_users: list[dict] = field(default_factory=list)
    ending_invites: list[Invitation] = field(default_factory=list)
    expired_invites: list[Invitation] = field(default_factory=list)
    duplicate_admins: list[list] = field(default_factory=list)
    cwng_unseen_guests: list[dict] = field(default_factory=list)
    update_available: bool = False

    @property
    def count(self) -> int:
        return (
            self.finish_setup
            + len(self.offline_servers)
            + bool(self.expiring_users)
            + bool(self.ending_invites)
            + bool(self.expired_invites)
            + bool(self.duplicate_admins)
            + bool(self.cwng_unseen_guests)
            + self.update_available
        )


def _offline_servers() -> list[dict]:
    """The servers that the last health check did not reach.

    Only the cache: the card refreshes every minute, and it must not start
    a check of each media server. The server health card of Home checks
    the servers and then asks this card to load again (serverHealthChecked).
    """
    from app.services.media.service import get_cached_server_health

    offline = []
    for server_id, stats in get_cached_server_health().items():
        if "error" in stats or not stats.get("server_stats"):
            offline.append(
                {
                    "id": server_id,
                    "name": stats.get("server_name", ""),
                    "type": stats.get("server_type", ""),
                    "error": stats.get("error"),
                }
            )
    return sorted(offline, key=lambda server: server["name"].lower())


def _unused_invites(now: datetime.datetime):
    """Limited invitations with no use, which end soon or ended recently.

    *now* is naive UTC, as the database stores the dates.
    """
    ending, expired = [], []
    query = Invitation.query.filter(
        Invitation.expires.is_not(None),
        Invitation.used.is_not(True),
        Invitation.unlimited.is_not(True),
        # With a number of people, one used place is a use.
        Invitation.id.not_in(
            db.select(invitation_places.c.invite_id).where(
                invitation_places.c.used_at.is_not(None)
            )
        ),
        Invitation.expires > now - INVITES_EXPIRED_WINDOW,
        Invitation.expires <= now + INVITES_ENDING_WINDOW,
    ).order_by(Invitation.expires)
    for invite in query:
        if invite.expires.replace(tzinfo=None) > now:
            ending.append(invite)
        else:
            expired.append(invite)
    return ending, expired


def collect() -> NeedsYou:
    now = datetime.datetime.now(datetime.UTC)
    ending, expired = _unused_invites(now.replace(tzinfo=None))
    try:
        offline = _offline_servers()
    except Exception:
        offline = []
    from app.services.cwng_unseen import listed as cwng_unseen_guests

    return NeedsYou(
        finish_setup=MediaServer.query.first() is None,
        offline_servers=offline,
        expiring_users=get_expiring_this_week_users(),
        ending_invites=ending,
        expired_invites=expired,
        duplicate_admins=admin_identity.duplicate_groups(),
        cwng_unseen_guests=cwng_unseen_guests(),
        update_available=check_update_available(os.getenv("APP_VERSION", "dev")),
    )

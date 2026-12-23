"""What's new: a short tour of the changes of a release, for the admins.

An edition is one dialog: a title, an intro line and some cards. Only the
latest edition shows. Each admin account sees it one time, on the first
admin page after the upgrade. ``admin_account.whats_new_seen`` holds the ID
of the last edition that the account closed:

* The accounts from before the column have NULL, so they see it.
* A new account (``/setup/``, Settings > Admins, an LDAP sign-in) starts at
  the latest edition (the column default), so a new install does not show
  it. Such an admin did not know the old pages.

To add an edition, add an ``Edition`` at the end of ``EDITIONS``. Give it a
new ID. Each card has an illustration in ``whats_new/_visuals.html``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from flask_babel import LazyString
from flask_babel import lazy_gettext as _l

# A text of an edition: _l() translates it when a page shows it.
Text = str | LazyString

RELEASES_URL = "https://github.com/wizarrrr/wizarr/releases"
_RELEASE_VERSION = re.compile(r"v?\d+\.\d+\.\d+")


@dataclass(frozen=True)
class Card:
    """One card of an edition. "Show me" closes the dialog and loads *url*.

    *visual* is the name of the illustration. *target* is where htmx puts
    the page: ``#content`` (an admin section, with *hash* in the address
    bar) or the body of a dialog, for example ``#inviteModalContent``.
    """

    id: str
    title: Text
    text: Text
    visual: str
    url: str
    hash: str | None = None
    target: str = "#content"


@dataclass(frozen=True)
class Edition:
    id: str
    title: Text
    intro: Text
    cards: tuple[Card, ...]


EDITIONS: tuple[Edition, ...] = (
    Edition(
        id="2026-12-cinema",
        title=_l("Welcome to the new Wizarr"),
        intro=_l("Wizarr has a new look. Here is what changed."),
        cards=(
            Card(
                id="home",
                title=_l("Home and Needs you"),
                text=_l(
                    "Home starts with Needs you, a list of the items that need your attention."
                ),
                visual="home",
                url="/home",
                hash="#",
            ),
            Card(
                id="people",
                title=_l("People"),
                text=_l(
                    "People shows users and invitations together, "
                    "and each person has one page with all their details."
                ),
                visual="people",
                url="/users",
                hash="#users",
            ),
            Card(
                id="invites",
                title=_l("New invitations"),
                text=_l(
                    "Create invitations in a side panel, "
                    "with a live preview of what your guest sees."
                ),
                visual="invite",
                url="/invite",
                target="#inviteModalContent",
            ),
            Card(
                id="servers",
                title=_l("Servers and Settings"),
                text=_l("Servers have their own page, and Settings are now in groups."),
                visual="servers",
                url="/settings/servers",
                hash="#servers",
            ),
            Card(
                id="unchanged",
                title=_l("Everything you had still works"),
                text=_l(
                    "Your users, invitations and settings did not change, "
                    "and old links still open the right page."
                ),
                visual="unchanged",
                url="/settings",
                hash="#settings",
            ),
        ),
    ),
)


def latest() -> Edition | None:
    return EDITIONS[-1] if EDITIONS else None


def latest_id() -> str | None:
    """The column default of ``admin_account.whats_new_seen``."""
    edition = latest()
    return edition.id if edition else None


def _position(edition_id: str | None) -> int:
    """The position of the edition in EDITIONS, -1 for NULL or an unknown ID."""
    for position, edition in enumerate(EDITIONS):
        if edition.id == edition_id:
            return position
    return -1


def is_known(edition_id: str | None) -> bool:
    return _position(edition_id) >= 0


def _account(user):
    """The AdminAccount of *user*, or None.

    The sign-in modes without a Wizarr account (Cloudflare Access,
    DISABLE_BUILTIN_AUTH) have no row to keep the state in.
    """
    from app.models import AdminAccount

    return user if isinstance(user, AdminAccount) else None


def pending_for(user) -> Edition | None:
    """The edition that opens by itself for *user*, or None."""
    edition = latest()
    account = _account(user)
    if edition is None or account is None:
        return None
    return None if account.whats_new_seen == edition.id else edition


def mark_seen(user, edition_id: str) -> bool:
    """Keep that *user* closed the edition. Return False for an unknown ID.

    The state only moves forward: a page that was open from before an
    upgrade does not bring back the newer edition.
    """
    from app.extensions import db

    position = _position(edition_id)
    if position < 0:
        return False
    account = _account(user)
    if account is not None and _position(account.whats_new_seen) < position:
        account.whats_new_seen = edition_id
        db.session.commit()
    return True


def release_notes_url(version: str) -> str:
    """The GitHub release of *version*, or the list of releases."""
    if _RELEASE_VERSION.fullmatch(version or ""):
        tag = version if version.startswith("v") else f"v{version}"
        return f"{RELEASES_URL}/tag/{tag}"
    return RELEASES_URL

import datetime
import logging
import secrets
import string
from typing import Any, NamedTuple, cast

from flask import has_request_context, request
from flask_babel import gettext as _
from sqlalchemy import and_, or_  # type: ignore

from app.extensions import db
from app.models import (
    Invitation,
    Library,
    MediaServer,
    User,
    invitation_places,
    invitation_servers,
    invitation_users,
)
from app.services import browser_id
from app.services.admin_identity import identity_key
from app.services.invite_texts import invite_texts
from app.services.plex_restrictions import PlexRestrictions

MIN_CODESIZE = 6  # Minimum allowed invite code length
MAX_CODESIZE = 10  # Maximum allowed invite code length (default for generated codes)
CODESET = string.ascii_uppercase + string.digits

# Backwards-compat alias for existing usages
CODESIZE = MAX_CODESIZE

# The largest number of people of one invitation. More people: "unlimited".
MAX_PEOPLE = 1000


def _generate_code() -> str:
    """Generate a random invite code using the full *maximum* length (10 characters)."""
    return "".join(secrets.choice(CODESET) for _ in range(MAX_CODESIZE))


def is_invite_valid(code: str) -> tuple[bool, str]:
    # Quick length sanity check before hitting DB
    if not (MIN_CODESIZE <= len(code) <= MAX_CODESIZE):
        return False, "Invalid code length"

    # Try to load the Invitation by code (case-insensitive)
    invitation = Invitation.query.filter(
        db.func.lower(Invitation.code) == code.lower()  # case insensitive
    ).first()
    if not invitation:
        return False, "Invalid code"
    now = datetime.datetime.now(datetime.UTC)
    # Make database datetime timezone-aware (assumes UTC) for comparison
    if invitation.expires:
        expires_aware = invitation.expires.replace(tzinfo=datetime.UTC)
        if expires_aware <= now:
            return False, "Invitation has expired."
    if is_used_up(invitation):
        return False, "Invitation has already been used."
    return True, "okay"


def _get_form_list(form: Any, key: str) -> list[str]:
    """Get list from form, handling both WTForms and dict."""
    if hasattr(form, "getlist"):
        # WTForms object
        return form.getlist(key) or []
    # Regular dict
    value = form.get(key, [])
    if isinstance(value, list):
        return value
    if value:
        return [str(value)]
    return []


def parse_max_people(value: Any) -> int | None:
    """The number of people of a new invitation, or None when none is given."""
    text = "" if value is None else str(value).strip()
    if not text:
        return None
    if text.isdecimal() and len(text) <= 4 and 2 <= int(text) <= MAX_PEOPLE:
        return int(text)
    raise ValueError(_("Enter a number of people from 2 to %(max)d.", max=MAX_PEOPLE))


def _check_authentik(unlimited: bool) -> None:
    """Tell the admin now what would stop the guest later."""
    from app.services.authentik import enrollment
    from app.services.authentik.client import AuthentikError

    if unlimited:
        # Each person who has the link could make accounts without end.
        raise ValueError(
            _("An invitation with an Authentik account needs a number of people.")
        )
    config = enrollment.configuration()
    if config is None:
        raise ValueError(_("Authentik is not turned on in Settings."))
    try:
        enrollment.client_for(config).check(config.enrollment_flow)
    except AuthentikError as e:
        raise ValueError(
            _("Wizarr cannot use Authentik: %(error)s.", error=str(e))
        ) from e


def create_invite(form: Any) -> Invitation:
    """Takes a WTForms or dict-like `form` with the same keys as your old version."""
    # generate or validate provided code
    code = (form.get("code") or _generate_code()).strip().upper()

    if (
        not (MIN_CODESIZE <= len(code) <= MAX_CODESIZE)
        or Invitation.query.filter_by(code=code).first()
    ):
        raise ValueError("Invalid or duplicate code")

    unlimited = bool(form.get("unlimited"))
    max_people = None if unlimited else parse_max_people(form.get("max_people"))

    now = datetime.datetime.now(datetime.UTC)
    expires_lookup = {
        "day": now + datetime.timedelta(days=1),
        "week": now + datetime.timedelta(days=7),
        "month": now + datetime.timedelta(days=30),
        "never": None,
    }

    create_authentik_user = bool(form.get("create_authentik_user"))
    if create_authentik_user:
        _check_authentik(unlimited)

    # ── servers ────────────────────────────────────────────────────────────
    # Get selected server IDs from checkboxes
    server_ids = _get_form_list(form, "server_ids")

    if not server_ids:
        # No servers selected - this is now an error condition
        raise ValueError("At least one server must be selected")

    servers = MediaServer.query.filter(MediaServer.id.in_(server_ids)).all()

    # Sort servers to ensure Plex servers come first for mixed invitations
    plex_servers = [s for s in servers if s.server_type == "plex"]
    other_servers = [s for s in servers if s.server_type != "plex"]
    servers = plex_servers + other_servers

    # Validate the library selection before creating anything. The invite picker
    # (server_library_picker.html) emits a hidden `library_picker_used` marker; if
    # it is present but no box is checked, the admin opened the picker and cleared
    # it. That is almost always a mistake rather than a request for an invite that
    # grants nothing (which the media backends cannot represent anyway), so reject
    # it and point them at the permissive default. When the picker was never opened
    # there is no marker and the redeem-time fallback still grants all enabled
    # libraries, so unattended invites are unaffected.
    #
    # The submitted IDs are validated by resolving them against Library rows that
    # actually belong to one of the selected servers, not by their raw presence:
    # a stale or nonexistent ID would otherwise pass this check while resolving
    # to zero libraries below, committing an unscoped invite that the picker
    # appeared to have restricted.
    selected_library_ids = [
        int(lid) for lid in _get_form_list(form, "libraries") if str(lid).isdigit()
    ]
    resolved_libraries = (
        Library.query.filter(
            Library.id.in_(selected_library_ids),
            Library.server_id.in_([s.id for s in servers]),
        ).all()
        if selected_library_ids
        else []
    )
    if form.get("library_picker_used") and not resolved_libraries:
        raise ValueError(
            "Select at least one library, or leave the library selector "
            "untouched to grant access to all enabled libraries."
        )

    # Only a Plex share can carry these filters.
    restrictions = (
        PlexRestrictions.from_form(form) if plex_servers else PlexRestrictions()
    )

    invite = Invitation(
        code=code,
        used=False,
        used_at=None,
        created=now,
        expires=expires_lookup.get(form.get("expires")),
        unlimited=unlimited,
        max_people=max_people,
        duration=form.get("duration") or None,
        plex_allow_sync=bool(form.get("allowsync") or form.get("allow_downloads")),
        plex_home=bool(form.get("plex_home")),
        plex_allow_channels=bool(
            form.get("plex_allow_channels") or form.get("allow_live_tv")
        ),
        wizard_bundle_id=(
            int(form.get("wizard_bundle_id")) if form.get("wizard_bundle_id") else None
        ),
        # Universal flags for all servers
        allow_downloads=bool(
            form.get("allow_downloads")
            or form.get("allowsync")
            or form.get("audiobookshelf_allow_downloads")
        ),
        allow_live_tv=bool(
            form.get("allow_live_tv") or form.get("plex_allow_channels")
        ),
        allow_mobile_uploads=bool(form.get("allow_mobile_uploads")),
        # Jellyfin-specific options
        max_active_sessions=(
            int(form.get("max_active_sessions").strip())
            if form.get("max_active_sessions")
            and str(form.get("max_active_sessions")).strip().isdigit()
            else None
        ),
        **restrictions.invitation_columns(),
        **invite_texts(form),
    )
    db.session.add(invite)
    db.session.flush()  # so invite.id exists, but not yet committed

    # Attach the selected servers via the new association table
    if servers:
        # Clear any existing server associations for this invite to avoid UNIQUE constraint violations
        # This handles cases where there might be leftover data from previous attempts
        db.session.execute(
            invitation_servers.delete().where(
                invitation_servers.c.invite_id == invite.id
            )
        )
        db.session.flush()  # Ensure the delete is committed before adding new records

        invite.servers.extend(servers)

    # Wire up library associations (resolved_libraries computed and validated above)
    if resolved_libraries:
        # Clear any existing library associations for this invite to avoid UNIQUE constraint violations
        # This handles cases where there might be leftover data from previous attempts
        from app.models import invite_libraries

        db.session.execute(
            invite_libraries.delete().where(invite_libraries.c.invite_id == invite.id)
        )
        db.session.flush()  # Ensure the delete is committed before adding new records

        # Since we're now using unique library IDs from the frontend,
        # we shouldn't have duplicates, but we'll keep the deduplication
        # logic as a safety measure
        seen_lib_ids = set()
        for lib in resolved_libraries:
            if lib.id not in seen_lib_ids:
                seen_lib_ids.add(lib.id)
                invite.libraries.append(lib)

    # Wire up LDAP user creation flag
    invite.create_ldap_user = bool(form.get("create_ldap_user"))
    invite.create_authentik_user = create_authentik_user

    db.session.commit()
    return invite


# ─── Multi-server helpers ───────────────────────────────────────────────────


def find_joined_user(
    code: str, server_id: int, *, username: str = "", email: str = ""
) -> User | None:
    """The user an invitee just created on this server through this invite.

    Matched on the code and server, then on whichever of username or email the
    invitee gave: an unlimited invite has one row per person, and an email-only
    join has no username. Newest first. Logs when nothing matches.
    """
    query = User.query.filter_by(code=code, server_id=server_id)
    given = []
    if username:
        given.append(User.username == username)
    if email:
        given.append(User.email == email)
    if given:
        query = query.filter(or_(*given))
    user = query.order_by(User.id.desc()).first()
    if user is None:
        logging.error(
            "User lookup failed for code=%s, server_id=%s. Server has %d users, "
            "code has %d users globally.",
            code,
            server_id,
            User.query.filter_by(server_id=server_id).count(),
            User.query.filter_by(code=code).count(),
        )
    return user


def mark_server_used(
    inv: Invitation, server_id: int, user: "User | None" = None, place: Any = None
) -> None:
    """Mark the invitation as used for a specific server.

    When all attached servers are used we also flip the legacy `inv.used` flag
    so older paths continue to see the invite as consumed.

    This function automatically infers the user association from the invitation's
    used_by field or by finding a user with matching invitation code and server.

    After marking as used, it syncs users from the media server to ensure the
    newly created user appears in the users list.

    With a number of people, the user has *place*, or the place that this
    request claimed.
    """
    if inv.max_people:
        claim = _Claim.of_request()
        if place is None and claim:
            place = _place(inv, claim.place_id)
            if user:
                # When a statement below fails, the release records the account.
                claim.accounts[server_id] = user.id
        _mark_place_used(inv, server_id, place)
    db.session.execute(
        invitation_servers.update()
        .where(
            and_(
                invitation_servers.c.invite_id == inv.id,
                invitation_servers.c.server_id == server_id,
            )
        )
        .values(used=True, used_at=datetime.datetime.now(datetime.UTC))
    )

    # Check if *all* servers are now used (only for limited invitations)
    row = db.session.execute(
        invitation_servers.select().where(invitation_servers.c.invite_id == inv.id)
    ).all()
    one_person = not inv.unlimited and not inv.max_people
    if row and all(r.used for r in row) and one_person:  # type: ignore
        # For limited invitations, mark as fully used when all servers are used
        # For unlimited invitations, this should already be True from the first usage
        inv.used = True
        inv.used_at = datetime.datetime.now(datetime.UTC)

    # Find or use the provided user who used this invitation on this server
    from app.models import User
    from app.services import email as guest_email

    # Only for a user that the caller names: the search below can find a guest
    # of an earlier join.
    new_account = guest_email.account_of(user) if user else None
    if not user:
        # No user provided, try to find by invitation code and server
        # Debug: List all users for this server and invitation code
        all_users = User.query.filter_by(server_id=server_id).all()
        users_with_code = User.query.filter_by(code=inv.code).all()
        logging.info(
            f"Debug: Server {server_id} has {len(all_users)} total users, "
            f"{len(users_with_code)} users with code '{inv.code}'"
        )
        for u in users_with_code:
            logging.info(
                f"  User with code '{inv.code}': {u.username} (server_id={u.server_id})"
            )

        # With a number of people, the first user can be another person.
        if not inv.max_people:
            user = User.query.filter_by(code=inv.code, server_id=server_id).first()
    else:
        logging.info(
            f"Using provided user {user.username} for invitation {inv.code} on server {server_id}"
        )

    if user:
        # Add this user to the invitation's users if not already present
        # This handles the many-to-many relationship properly
        existing_usage = db.session.execute(
            invitation_users.select().where(
                and_(
                    invitation_users.c.invite_id == inv.id,
                    invitation_users.c.user_id == user.id,
                )
            )
        ).first()

        if not existing_usage:
            # Record this user's usage of the invitation
            db.session.execute(
                invitation_users.insert().values(
                    invite_id=inv.id,
                    user_id=user.id,
                    used_at=datetime.datetime.now(datetime.UTC),
                    server_id=server_id,
                )
            )
            logging.info(
                f"Successfully recorded usage of invitation {inv.code} by user {user.username} on server {server_id}"
            )

        # Maintain backward compatibility: set used_by_id to the first user if not set
        if not inv.used_by_id:
            inv.used_by_id = user.id
            inv.used_by = user
    else:
        # User not found even after syncing - this is an issue
        logging.error(
            f"User not found for invitation {inv.code} on server {server_id} even after syncing. "
            f"Available users on this server: {[u.username + f'(code={u.code})' for u in all_users]}. "
            f"The invitation-user relationship cannot be created."
        )

    # For unlimited invitations, mark as used after first usage
    # This allows the invitation to show up correctly in the admin interface
    if inv.unlimited and not inv.used:
        inv.used = True
        inv.used_at = datetime.datetime.now(datetime.UTC)

    db.session.commit()
    guest_email.joined(inv, new_account)


# ─── One redemption at a time for limited invitations ──────────────────────

# A claim from claim_invitation() blocks other redemptions for this long. A
# request that stops before release_invitation() leaves its claim; after this
# time, a new redemption can take it. Gunicorn stops a request after 120 s.
INVITATION_CLAIM_TIMEOUT = datetime.timedelta(minutes=10)


def _utc_now_naive() -> datetime.datetime:
    # The DateTime columns have no time zone. Naive UTC values compare the
    # same way on SQLite and on PostgreSQL, whatever the session time zone.
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


def claim_invitation(
    inv: Invitation,
    server_ids: list[int],
    guest: "Guest | None" = None,
    *,
    proven: bool = False,
) -> datetime.datetime | None:
    """Reserve a limited invitation for one redemption, before any account exists.

    Only one caller at a time gets a claim for a server. That caller makes
    the accounts, records each server that succeeds with mark_server_used(),
    and then calls release_invitation() with the returned claim time, also
    after a failure. A caller that gets None must not make accounts.

    A conditional UPDATE sets ``used_at`` on the free invitation_server rows
    of ``server_ids`` and leaves ``used`` false. The claim succeeds only if it
    got all the unused rows. Because ``used`` does not change,
    is_invite_valid() in the join() of the media clients still accepts the
    code for the caller that won.

    Unlimited invitations are never claimed: many people can redeem them at
    the same time. Both functions commit or roll back the session, so call
    them when the session has no pending changes.

    An invitation for a number of people gives one place to ``guest``, and many
    people can have a claim at the same time. ``proven`` is True when a Plex
    sign-in shows who the guest is. With a Plex server, each claim needs it.
    """
    if inv.max_people:
        return _claim_place(inv, guest or Guest("", None), proven)

    now = _utc_now_naive()
    if inv.unlimited or not server_ids:
        return now

    from sqlalchemy.exc import IntegrityError

    invite_id = inv.id
    pairs = invitation_servers.c
    of_servers = and_(pairs.invite_id == invite_id, pairs.server_id.in_(server_ids))

    claimed = db.session.execute(
        invitation_servers.update()
        .where(
            of_servers,
            pairs.used.is_(False),
            or_(
                pairs.used_at.is_(None),
                pairs.used_at < now - INVITATION_CLAIM_TIMEOUT,
            ),
        )
        .values(used_at=now)
    ).rowcount
    unused = db.session.execute(
        db.select(db.func.count())
        .select_from(invitation_servers)
        .where(of_servers, pairs.used.is_(False))
    ).scalar_one()
    if claimed and claimed == unused:
        db.session.commit()
        return now

    db.session.rollback()
    if claimed or unused:
        # Another redemption holds the claim for some of these servers.
        return None
    if db.session.execute(db.select(pairs.invite_id).where(of_servers)).first():
        # The invitation is used on all of these servers.
        return None

    # An old invitation without invitation_server rows. Add them as claimed:
    # the primary key lets only one redemption add them, and
    # mark_server_used() can then record the use.
    try:
        db.session.execute(
            invitation_servers.insert(),
            [
                {
                    "invite_id": invite_id,
                    "server_id": sid,
                    "used": False,
                    "used_at": now,
                }
                for sid in server_ids
            ],
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return None
    return now


def release_invitation(
    inv: Invitation, server_ids: list[int], claimed_at: datetime.datetime | None
) -> None:
    """End a claim from claim_invitation() for the same servers.

    ``claimed_at`` is the value that claim_invitation() returned. Only the
    rows that still hold that claim become free: after INVITATION_CLAIM_TIMEOUT
    another redemption can take the claim, and this release must not end it.
    Servers that mark_server_used() recorded stay used. The other servers
    become free again, so the invitee can try again after a failure. This
    function does not raise: if the release fails, the claim expires after
    INVITATION_CLAIM_TIMEOUT.
    """
    from sqlalchemy.exc import SQLAlchemyError

    invite_id = None
    try:
        if not db.session.is_active:
            # A failed statement during provisioning left the transaction open.
            db.session.rollback()
        invite_id = inv.id
        if inv.max_people:
            _release_place(inv, claimed_at)
            return
        if inv.unlimited or not server_ids or claimed_at is None:
            return

        pairs = invitation_servers.c
        db.session.execute(
            invitation_servers.update()
            .where(
                pairs.invite_id == invite_id,
                pairs.server_id.in_(server_ids),
                pairs.used.is_(False),
                pairs.used_at == claimed_at,
            )
            .values(used_at=None)
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        logging.exception("Could not release the claim on invitation %s", invite_id)


def unused_servers(inv: Invitation, servers: list) -> list:
    """The servers of a limited invitation that no redemption has used yet.

    An unlimited invitation keeps all its servers. Call this after
    claim_invitation(), so that no other redemption changes the rows. With a
    number of people, these are the servers that the person of the claimed
    place has not done.
    """
    if inv.max_people:
        place = _claimed_place(inv)
        done = place.servers_done if place else [s.id for s in servers if s]
        return [server for server in servers if server and server.id not in done]
    if inv.unlimited:
        return list(servers)
    used = set(
        db.session.execute(
            db.select(invitation_servers.c.server_id).where(
                invitation_servers.c.invite_id == inv.id,
                invitation_servers.c.used.is_(True),
            )
        ).scalars()
    )
    return [server for server in servers if server and server.id not in used]


# ─── Invitations for a number of people ─────────────────────────────────────
# Each person has one row in invitation_place, on one server or on many. The
# number of rows with a used_at is the number of used places. A row with a
# fresh claimed_at is reserved: a request makes accounts for this person now.


class Guest(NamedTuple):
    """The names that a person gave. The e-mail address can be missing.

    One name in other letters ("Alice", "alice ") is one name, as for the names
    of the admins.
    """

    username: str
    email: str | None

    @classmethod
    def of(cls, username: str | None, email: str | None) -> "Guest":
        return cls(identity_key(username), identity_key(email) or None)

    def is_person_of(self, place: Any) -> bool:
        """True when the names can be of the person who has the place."""
        if self.email and place.email:
            return self.email == place.email
        return self.username == place.username


class _Claim:
    """The place that this request claimed, and the accounts that it made.

    A browser can have more than one place, and two tabs can work at the same
    time. So a request marks and releases only the place that it claimed.
    """

    KEY = "wizarr.invite_place"

    def __init__(self, place_id: str):
        self.place_id = place_id
        self.accounts: dict[int, int] = {}  # server id -> user id

    def keep(self) -> None:
        # Not in flask.g: handle_oauth_token() has an app context of its own.
        request.environ[self.KEY] = self

    @classmethod
    def of_request(cls) -> "_Claim | None":
        return request.environ.get(cls.KEY) if has_request_context() else None


def _place(inv: Invitation, place_id: str) -> Any:
    places = invitation_places.c
    return db.session.execute(
        db.select(invitation_places).where(
            places.id == place_id, places.invite_id == inv.id
        )
    ).first()


def _claimed_place(inv: Invitation) -> Any:
    """The place that this request claimed in the invitation, or None."""
    claim = _Claim.of_request()
    return _place(inv, claim.place_id) if claim else None


def _places_with_name(inv: Invitation, guest: Guest) -> list[Any]:
    """The places with this username or this e-mail: none, one or two."""
    places = invitation_places.c
    names = [places.username == guest.username]
    if guest.email:
        names.append(places.email == guest.email)
    return list(
        db.session.execute(
            db.select(invitation_places).where(places.invite_id == inv.id, or_(*names))
        ).all()
    )


def _place_of(inv: Invitation, guest: Guest) -> Any:
    """The place of this guest, or None."""
    places = _places_with_name(inv, guest)
    if len(places) == 1 and guest.is_person_of(places[0]):
        return places[0]
    return None


def places_used(invitations: list[Invitation]) -> dict[int, int]:
    """The number of used places of each invitation for a number of people."""
    used = {inv.id: 0 for inv in invitations if inv.max_people}
    if used:
        places = invitation_places.c
        rows = db.session.execute(
            db.select(places.invite_id, db.func.count())
            .where(places.invite_id.in_(list(used)), places.used_at.is_not(None))
            .group_by(places.invite_id)
        )
        used.update(tuple(row) for row in rows)
    return used


def _own_places(inv: Invitation) -> list[Any]:
    """The places that this browser took in the invitation."""
    browser = browser_id.current()
    if browser is None:
        return []
    places = invitation_places.c
    return list(
        db.session.execute(
            db.select(invitation_places).where(
                places.invite_id == inv.id, places.browser == browser
            )
        ).all()
    )


def is_used_up(inv: Invitation) -> bool:
    """True when the invitation accepts nobody from this browser any more.

    An invitation for a number of people is used when all places are taken.
    A person who has a place and not all servers yet can still continue.
    """
    if inv.unlimited or not inv.used:
        return False
    if not inv.max_people:
        return True
    servers = {server.id for server in cast(Any, inv.servers)}
    return all(servers <= set(place.servers_done) for place in _own_places(inv))


def servers_done(inv: Invitation, guest: Guest) -> set[int]:
    """The ids of the servers where this guest has an account from the invitation."""
    place = _place_of(inv, guest)
    return set(place.servers_done) if place else set()


def resume_place(inv: Invitation, guest: Guest) -> None:
    """Give this browser the place of a guest who signed in with Plex."""
    place = _place_of(inv, guest)
    if place:
        browser_id.keep()
        db.session.execute(
            invitation_places.update()
            .where(invitation_places.c.id == place.id)
            .values(browser=browser_id.current())
        )
        db.session.commit()


def needs_plex_sign_in(inv: Invitation) -> bool:
    """True when the places are for Plex accounts: the sign-in takes the place."""
    return bool(inv.max_people) and any(
        server.server_type == "plex" for server in cast(Any, inv.servers)
    )


def name_taken_message(inv: Invitation, guest: Guest) -> str | None:
    """The text for a guest who gave a name of another person, or None."""
    if not inv.max_people:
        return None
    browser = browser_id.current()
    places = [place for place in _places_with_name(inv, guest) if place.used_at]
    if guest.email and any(
        place.email == guest.email and place.browser != browser for place in places
    ):
        return _("This e-mail address has already been used with this invitation.")
    own = _place_of(inv, guest)
    if any(
        place.username == guest.username and not (own and place.browser == browser)
        for place in places
    ):
        return _("This username is already taken. Choose another username.")
    return None


def _accounts(place: Any, *filters: Any) -> list[User]:
    """The users with these filters and the names of the person of the place.

    The names are compared in Python: lower() of SQLite changes only ASCII.
    """
    users = db.session.execute(db.select(User).where(*filters)).scalars()
    return [
        user
        for user in users
        if Guest.of(user.username, user.email).is_person_of(place)
    ]


def accounts_of_guest(inv: Invitation) -> set[int]:
    """The ids of the users that the guest of this request got from the invitation."""
    place = _claimed_place(inv) if inv.max_people else None
    if place is None:
        return set()
    of_invitation = User.used_invitations.any(Invitation.id == inv.id)
    return {user.id for user in _accounts(place, of_invitation)}


def _lock_places(inv: Invitation) -> None:
    """Let only one transaction at a time count the places of the invitation.

    The statement changes nothing, but it is a write: SQLite gives the write
    lock to one connection until the commit or the rollback. A different
    database locks the row.
    """
    invitation = Invitation.__table__
    db.session.execute(
        invitation.update().where(invitation.c.id == inv.id).values(id=invitation.c.id)
    )


def _claim_place(
    inv: Invitation, guest: Guest, proven: bool
) -> datetime.datetime | None:
    """Reserve a place for this guest. Return the claim time, or None."""
    if needs_plex_sign_in(inv) and not proven:
        return None

    places = invitation_places.c
    now = _utc_now_naive()

    # End the claims of the requests that died.
    dead = db.session.execute(
        db.select(invitation_places).where(
            places.invite_id == inv.id,
            places.claimed_at < now - INVITATION_CLAIM_TIMEOUT,
        )
    ).all()
    for place in dead:
        _end_claim(inv, place)

    _lock_places(inv)
    same_name = _places_with_name(inv, guest)
    place = _place_of(inv, guest)
    if place:
        # The guest comes back, for example after a server failed. The browser
        # or a Plex sign-in shows that it is the same guest.
        free = place.claimed_at is None and (
            proven or place.browser == browser_id.current()
        )
    else:
        taken = db.session.execute(
            db.select(db.func.count())
            .select_from(invitation_places)
            .where(places.invite_id == inv.id)
        ).scalar_one()
        free = not same_name and taken < inv.max_people
    if not free:
        db.session.rollback()
        return None

    browser_id.keep()
    if place:
        place_id = place.id
        db.session.execute(
            invitation_places.update()
            .where(places.id == place_id)
            .values(
                claimed_at=now,
                email=place.email or guest.email,
                browser=browser_id.current(),
            )
        )
    else:
        place_id = secrets.token_urlsafe(16)
        db.session.execute(
            invitation_places.insert().values(
                id=place_id,
                invite_id=inv.id,
                # A form without a username makes no account. It must not block
                # another such form.
                username=guest.username or place_id,
                email=guest.email,
                browser=browser_id.current(),
                claimed_at=now,
                servers_done=[],
            )
        )
    db.session.commit()
    _Claim(place_id).keep()
    return now


def _release_place(inv: Invitation, claimed_at: datetime.datetime | None) -> None:
    """End the claim of this request."""
    claim = _Claim.of_request()
    place = _place(inv, claim.place_id) if claim else None
    if claim and place and claimed_at and place.claimed_at == claimed_at:
        _end_claim(inv, place, claim.accounts)


def _end_claim(
    inv: Invitation, place: Any, accounts: dict[int, int] | None = None
) -> None:
    """End the claim of a place. A place without an account becomes free again.

    When mark_server_used() failed, for example because the database was
    locked, the user of the join is there and the place is not marked. Then the
    place is marked here. Such a user is in *accounts*, or is newer than the
    claim. A Plex user counts only in *accounts*: it is older than the share.
    """
    servers = [s.id for s in cast(Any, inv.servers) if s.server_type != "plex"]
    made = {
        user.server_id: user.id
        for user in _accounts(
            place,
            db.func.lower(User.code) == inv.code.lower(),
            User.server_id.in_(servers),
            User.created_at >= place.claimed_at,
        )
    } | (accounts or {})
    for server_id, user_id in made.items():
        if server_id not in place.servers_done:
            mark_server_used(inv, server_id, db.session.get(User, user_id), place)

    places = invitation_places.c
    this_claim = and_(places.id == place.id, places.claimed_at == place.claimed_at)
    db.session.execute(
        invitation_places.delete().where(this_claim, places.used_at.is_(None))
    )
    db.session.execute(
        invitation_places.update().where(this_claim).values(claimed_at=None)
    )
    db.session.commit()


def _mark_place_used(inv: Invitation, server_id: int, place: Any) -> None:
    """Record that the person of the place has an account on the server.

    The first account uses the place. When it is the last place, the
    invitation is used. The caller commits.
    """
    _lock_places(inv)
    place = _place(inv, place.id) if place else None
    if place is None:
        raise RuntimeError(f"No place is claimed on invitation {inv.id}")
    now = _utc_now_naive()
    db.session.execute(
        invitation_places.update()
        .where(invitation_places.c.id == place.id)
        .values(
            used_at=place.used_at or now,
            servers_done=sorted({*place.servers_done, server_id}),
        )
    )
    if places_used([inv])[inv.id] >= inv.max_people:
        inv.used = True
        inv.used_at = inv.used_at or now

import datetime
import logging
import math
import os
from collections import defaultdict
from typing import NamedTuple

from flask import (
    Blueprint,
    Response,
    abort,
    get_template_attribute,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_babel import _
from flask_login import current_user, login_required
from markupsafe import escape
from sqlalchemy.orm.attributes import set_committed_value

from app.extensions import db, limiter
from app.jinja_filters import local_date, local_to_utc
from app.models import (
    ExpiredUser,
    Invitation,
    LDAPConfiguration,
    Library,
    MediaServer,
    PasswordResetToken,
    Settings,
    User,
    invitation_servers,
    invitation_users,
)
from app.services import admin_identity, whats_new
from app.services.authentik.enrollment import configuration as authentik_configuration
from app.services.expiry import (
    ENABLE_SERVER_TYPES,
    EnableAccountError,
    enable_account,
    get_expiring_this_week_users,
)
from app.services.identity_linking import (
    delete_empty_identities,
    link_user_accounts,
    primary_account,
)
from app.services.invite_defaults import sheet_values
from app.services.invites import create_invite, places_used
from app.services.media.delete_failure import failure_reason, server_is_unreachable
from app.services.media.service import (
    EMAIL_RE,
    delete_user,
    forget_user,
    get_now_playing_all_servers,
    has_remote_account,
    scan_libraries_for_server,
    upsert_scanned_libraries,
)
from app.services.person_page import display_name as person_name
from app.services.public_url import browser_base, get_public_url, public_link
from app.services.update_check import (
    check_update_available,
    get_manifest_last_fetch,
    get_sponsors,
)
from app.services.user_email import (
    InvalidEmailError,
    set_user_email,
)

admin_bp = Blueprint("admin", __name__)

# Number of identity groups (user cards) on one page of the Users table.
USERS_PAGE_SIZE = 50
# Number of invitation cards on one page of the Invitations table.
INVITES_PAGE_SIZE = 50
# Number of rows that the expired-users history loads at one time.
EXPIRED_USERS_PAGE_SIZE = 25

# Invite codes that mean "no invitation".
_PLACEHOLDER_CODES = ("None", "empty")


@admin_bp.route("/admin")
@login_required
def dashboard():
    # The update and security notices show above each section (admin.html),
    # and also in the "Needs you" card of Home.
    version = os.getenv("APP_VERSION", "dev")
    return render_template(
        "admin.html",
        sponsors=get_sponsors(),
        version=version,
        manifest_last_fetch=get_manifest_last_fetch(),
        update_available=check_update_available(version),
        duplicate_admins=admin_identity.duplicate_groups(),
        whats_new=whats_new.latest(),
        whats_new_pending=whats_new.pending_for(current_user) is not None,
    )


# New home dashboard with now playing cards
@admin_bp.route("/home")
@login_required
def home():
    if not request.headers.get("HX-Request"):
        return redirect(url_for(".dashboard"))

    servers = MediaServer.query.order_by(MediaServer.name).all()
    return render_template("admin/home.html", servers=servers)


@admin_bp.route("/needs-you-card")
@login_required
def needs_you_card():
    """The "Needs you" card of Home: what the admin must look at."""
    from app.services import needs_you

    return render_template("admin/needs_you_card.html", needs=needs_you.collect())


# HTMX endpoint for now playing cards
@admin_bp.route("/now-playing-cards")
@login_required
def now_playing_cards():
    try:
        from app.services.image_proxy import ImageProxyService

        sessions = get_now_playing_all_servers()

        # Generate image proxy tokens for all URLs
        for session in sessions:
            server_id = session.get("server_id")

            # Generate token for artwork_url
            if session.get("artwork_url"):
                session["artwork_token"] = ImageProxyService.generate_token(
                    session["artwork_url"], server_id
                )

            # Generate token for thumbnail_url
            if session.get("thumbnail_url"):
                session["thumbnail_token"] = ImageProxyService.generate_token(
                    session["thumbnail_url"], server_id
                )

            # Generate token for fallback_artwork_url
            if session.get("fallback_artwork_url"):
                session["fallback_artwork_token"] = ImageProxyService.generate_token(
                    session["fallback_artwork_url"], server_id
                )

        return render_template("admin/now_playing_cards.html", sessions=sessions)
    except Exception as e:
        logging.error(f"Failed to get now playing data: {e}")
        return render_template(
            "admin/now_playing_cards.html", sessions=[], error=str(e)
        )


# Invitations – landing page
@admin_bp.route("/invite", methods=["GET", "POST"])
@login_required
@limiter.limit("30 per minute", methods=["POST"])
def invite():
    if not request.headers.get("HX-Request"):
        return redirect(url_for(".dashboard"))

    # All servers for dropdown
    servers = MediaServer.query.order_by(MediaServer.name).all()
    first_server = servers[0] if servers else None

    # Determine which server is being targeted (id from form or query)
    if request.method == "POST":
        chosen_ids = request.form.getlist("server_ids") or (
            [request.form.get("server_id")] if request.form.get("server_id") else []
        )
    else:
        chosen_ids = (
            [request.args.get("server_id")] if request.args.get("server_id") else []
        )

    # pick first selected server to drive contextual UI (plex-specific toggles etc.)
    target_server = None
    for sid in chosen_ids:
        if sid:
            target_server = db.session.get(MediaServer, int(sid))
            break
    if not target_server:
        target_server = first_server

    server_type = target_server.server_type if target_server else None
    allow_downloads = bool(getattr(target_server, "allow_downloads", False))
    allow_live_tv = bool(getattr(target_server, "allow_live_tv", False))

    # Check LDAP configuration
    ldap_config = LDAPConfiguration.query.first()
    ldap_enabled = ldap_config and ldap_config.enabled
    authentik_enabled = authentik_configuration() is not None

    if request.method == "POST":
        from app.models import WizardBundle

        bundles = WizardBundle.query.order_by(WizardBundle.name).all()

        try:
            invite = create_invite(request.form)
        except ValueError as e:
            # Return user-friendly error message
            error_message = str(e)
            return render_template(
                "modals/invite.html",
                error_message=error_message,
                server_type=server_type,
                allow_downloads=allow_downloads,
                allow_live_tv=allow_live_tv,
                servers=servers,
                chosen_server_id=target_server.id if target_server else None,
                bundles=bundles,
                ldap_enabled=ldap_enabled,
                authentik_enabled=authentik_enabled,
                values=sheet_values(),
            ), 400

        link = public_link(f"/j/{invite.code}", browser_base())

        invitations = Invitation.query.order_by(Invitation.created.desc()).all()
        response = make_response(
            render_template(
                "modals/invite.html",
                link=link,
                invitations=invitations,
                server_type=server_type,
                allow_downloads=allow_downloads,
                allow_live_tv=allow_live_tv,
                servers=servers,
                chosen_server_id=target_server.id if target_server else None,
                bundles=bundles,
                ldap_enabled=ldap_enabled,
                authentik_enabled=authentik_enabled,
            )
        )
        # The invitations table of People loads again on this event.
        response.headers["HX-Trigger"] = "refreshInviteTable"
        return response

    # GET → initial render
    from app.models import WizardBundle

    bundles = WizardBundle.query.order_by(WizardBundle.name).all()
    return render_template(
        "modals/invite.html",
        server_type=server_type,
        allow_downloads=allow_downloads,
        allow_live_tv=allow_live_tv,
        servers=servers,
        chosen_server_id=target_server.id if target_server else None,
        bundles=bundles,
        ldap_enabled=ldap_enabled,
        authentik_enabled=authentik_enabled,
        values=sheet_values(),
    )


# standalone /invites page (shell around HTMX)
@admin_bp.route("/invites")
@login_required
def invites():
    if not request.headers.get("HX-Request"):
        return redirect(url_for(".dashboard") + "#invites")
    servers = MediaServer.query.order_by(MediaServer.name).all()
    return render_template(
        "admin/invites.html", servers=servers, counts=_people_counts()
    )


@admin_bp.route("/invite/table", methods=["POST"])
@login_required
def invite_table():
    """
    HTMX partial that renders the invitation cards grid.

    Accepts:
      - server filter via POST form data (preferred) or querystring (?server=ID)
      - delete action via querystring (?delete_id=ID)

    Returns the 'tables/invite_card.html' partial.
    """
    # ------------------------------------------------------------------
    # 1. Handle server filter + optional delete action
    # ------------------------------------------------------------------
    server_filter = request.form.get("server") or request.args.get("server")

    if raw_delete_id := request.args.get("delete_id"):
        # Delete by primary key. Deleting by code broke when a code contained a
        # trailing space: the browser strips it from the query string, so the
        # exact-match lookup never matched and the invitation became undeletable.
        #
        # Use an explicit ?delete_id= parameter rather than reusing the old
        # ?delete= (which carried an invite *code*): a stale numeric code from a
        # cached page could otherwise be read as an unrelated invitation *id* and
        # delete the wrong row. Old cached ?delete= requests now simply no-op.
        #
        # Parse defensively — str.isdigit() accepts values int() rejects (e.g.
        # "²") and over-long digit strings hit Python's int-conversion limit,
        # so an unguarded int() would raise and 500. Treat anything unparseable as
        # a no-op.
        try:
            delete_pk = int(raw_delete_id)
        except (TypeError, ValueError):
            delete_pk = None
        if delete_pk is not None:
            invitation = db.session.get(Invitation, delete_pk)
            if invitation:
                # CASCADE handles association-table cleanup
                db.session.delete(invitation)
                db.session.commit()

    # ------------------------------------------------------------------
    # 2. Base query (libraries + servers)
    # ------------------------------------------------------------------
    # Use selectinload for the collections. A joinedload of three collections
    # in one SELECT gives a cartesian product (libraries x servers x users).
    query = Invitation.query.options(
        db.selectinload(Invitation.libraries).joinedload(Library.server),
        db.selectinload(Invitation.servers).selectinload(MediaServer.libraries),
        db.selectinload(Invitation.users).joinedload(User.identity),
        db.selectinload(Invitation.wizard_bundle),
    ).order_by(Invitation.created.desc(), Invitation.id.desc())

    # NOTE: If an invitation can point to *multiple* servers,
    # Invitation.server_id won’t filter correctly.
    # Instead join through the association table.
    if server_filter:
        try:
            server_id = int(server_filter)
        except ValueError:
            server_id = None
        if server_id:
            # Restrict to invitations linked to the selected server. Multi-server
            # invites match through the association table (Invitation.servers).
            # Legacy single-server invites have no association rows and carry the
            # server on Invitation.server_id; the rest of the app treats those as
            # `servers or [server]`, so include them here too — but only when they
            # have no association rows, so a stale legacy server_id can't broaden a
            # genuine multi-server invite.
            query = query.filter(
                db.or_(
                    Invitation.servers.any(MediaServer.id == server_id),
                    db.and_(
                        ~Invitation.servers.any(),
                        Invitation.server_id == server_id,
                    ),
                )
            )

            srv = db.session.get(MediaServer, server_id)
            server_type = srv.server_type if srv else None
        else:
            server_type = None
    else:
        server_type = None

    # fallback: default settings when no filter
    if server_type is None:
        server_type_setting = Settings.query.filter_by(key="server_type").first()
        server_type = server_type_setting.value if server_type_setting else None

    # Paginate in SQL. The page number comes from the form (hx-vals) or the URL.
    page = max(request.values.get("page", default=1, type=int) or 1, 1)
    total = query.order_by(None).count()
    total_pages = max(math.ceil(total / INVITES_PAGE_SIZE), 1)
    page = min(page, total_pages)
    offset = (page - 1) * INVITES_PAGE_SIZE
    invites = query.offset(offset).limit(INVITES_PAGE_SIZE).all()

    # ------------------------------------------------------------------
    # 3. Build quick lookup: (invite_id, server_id) -> used bool
    # ------------------------------------------------------------------
    # Load only the rows for the invitations on this page.
    flags = {}
    if invites:
        raw_flags = db.session.execute(
            invitation_servers.select().where(
                invitation_servers.c.invite_id.in_([inv.id for inv in invites])
            )
        ).fetchall()
        flags = {(r.invite_id, r.server_id): bool(r.used) for r in raw_flags}
    used_places = places_used(invites)

    # ------------------------------------------------------------------
    # 4. Time context (timezone aware strongly recommended)
    # ------------------------------------------------------------------
    # Note: Currently using naive datetime. For timezone-aware implementation,
    # consider using zoneinfo.ZoneInfo with appropriate timezone.
    now = datetime.datetime.now(datetime.UTC)

    # ------------------------------------------------------------------
    # 5. Annotate invitations for the template (view-model enrichment)
    # ------------------------------------------------------------------
    for inv in invites:
        # The loop below replaces inv.used with the per-server flags. Keep the
        # stored flag: old invitations have no server rows.
        stored_used = bool(inv.used)

        # ---- expiry / expired ----
        if inv.expires:
            if isinstance(inv.expires, str):
                # Try a couple of formats; adjust as needed.
                expires_str = inv.expires  # Store as string for type safety
                for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
                    try:
                        inv.expires = datetime.datetime.strptime(
                            expires_str, fmt
                        ).replace(tzinfo=datetime.UTC)
                        break
                    except ValueError:
                        continue
            # ensure we have a datetime before comparing
            if isinstance(inv.expires, datetime.datetime):
                # Ensure timezone-aware comparison
                expires_aware = (
                    inv.expires
                    if inv.expires.tzinfo
                    else inv.expires.replace(tzinfo=datetime.UTC)
                )
                inv.expired = expires_aware < now
                inv.rel_expiry = _rel_string(expires_aware, now)  # NEW
            else:
                inv.expired = False
                inv.rel_expiry = _("Unknown")
        else:
            inv.expired = False
            inv.rel_expiry = _("Never")

        inv.people = _people_of(inv.users)

        # ---- group libraries by server ID (not name, to handle unique lookups) ----
        server_libs: dict[int, list[str]] = {}
        for lib in inv.libraries:
            if not lib.server:  # orphan guard
                continue
            server_libs.setdefault(lib.server.id, []).append(lib.name)
        # Sort names inside each group
        for lst in server_libs.values():
            lst.sort()

        # Store library mapping on invitation (not on shared server objects!)
        inv.server_library_map = server_libs
        inv.display_libraries = sorted(
            {lib.name for lib in inv.libraries if lib.server}
        )

        # ---- annotate child servers & compute rollups ----
        any_used = False
        all_used = True
        for srv in inv.servers:
            used = flags.get((inv.id, srv.id), False)
            srv.used_flag = used  # keep legacy
            srv.used = used  # NEW: normalised for template
            if used:
                any_used = True
            else:
                all_used = False

            # Don't modify the shared server object - store on invitation instead
            # The template will use inv.server_library_map[srv.id]
            libs = server_libs.get(srv.id, [])

            # Count libraries for display
            if libs:
                srv.library_count = len(libs)
            else:
                # Count all enabled libraries on this server for default library invitations
                srv.library_count = len([lib for lib in srv.libraries if lib.enabled])

            # normalise type attr (template looks at srv.type)
            srv.type = srv.server_type

            # Optional: if you track per-server user redemption, attach here.
            # setattr(srv, "used_by", <User or None>)

        if inv.max_people:
            # The flag of a server says that one person used it. This
            # invitation is used when all places are taken.
            all_used = stored_used
            inv.places_used = used_places[inv.id]

        inv.used = any_used
        inv.all_used = all_used

        # ---- top-level status dot ----
        if inv.expired or inv.all_used:
            inv.top_status = "expired"
        else:
            inv.top_status = "ok"

        # ---- status badge: expired, used, unlimited or active ----
        # A limited invitation is used up when the stored flag says so, or
        # when each of its servers is used. An unlimited one stays open.
        used_up = not inv.unlimited and (
            stored_used or (bool(inv.servers) and all_used)
        )
        if inv.expired:
            inv.status = "expired"
        elif used_up:
            inv.status = "used"
        elif inv.unlimited:
            inv.status = "unlimited"
        else:
            inv.status = "active"

    # ------------------------------------------------------------------
    # 6. Render partial
    # ------------------------------------------------------------------
    return render_template(
        "tables/invite_card.html",
        server_type=server_type,
        invitations=invites,
        rightnow=now,
        page=page,
        total=total,
        total_pages=total_pages,
        start_index=offset + 1 if invites else 0,
        end_index=offset + len(invites),
        public_url=get_public_url(),
    )


# ----------------------------------------------------------------------
# Helper: tiny relative time formatting
# ----------------------------------------------------------------------
def _rel_string(target: datetime.datetime, now: datetime.datetime) -> str:
    """Return a short relative expiry string: 'in 3d', 'in 5h', 'Expired', etc."""
    if target <= now:
        return _("Expired")
    delta = target - now
    secs = int(delta.total_seconds())
    mins = secs // 60
    hours = mins // 60
    days = hours // 24

    if days >= 2:
        return _("in %(n)d d", n=days)  # e.g. in 3 d
    if days == 1:
        return _("in 1 d")
    if hours >= 1:
        return _("in %(n)d h", n=hours)  # in 5 h
    if mins >= 1:
        return _("in %(n)d m", n=mins)  # in 45 m
    return _("soon")


@admin_bp.get("/invite/<int:invite_id>/delete-modal")
@login_required
def delete_invite_modal(invite_id: int):
    """Show the delete invitation confirmation modal."""
    invitation = db.get_or_404(Invitation, invite_id)
    return render_template("_partials/delete_invite_modal.html", invitation=invitation)


# Users
@admin_bp.route("/users")
@login_required
def users():
    if not request.headers.get("HX-Request"):
        return redirect(url_for(".dashboard") + "#users")

    servers = MediaServer.query.order_by(MediaServer.name).all()
    expiring_users = get_expiring_this_week_users()

    # The expired-users history loads lazily from /expired-users/table.
    return render_template(
        "admin/users.html",
        servers=servers,
        expiring_users=expiring_users,
        counts=_people_counts(),
    )


@admin_bp.route("/expired-users")
@login_required
def expired_users():
    """People, "Expired" tab. The rows load from /expired-users/table."""
    if not request.headers.get("HX-Request"):
        return redirect(url_for(".dashboard") + "#expired")
    return render_template("admin/expired_users.html", counts=_people_counts())


def _people_counts() -> dict[str, int]:
    """The numbers on the tabs of People."""
    return {
        "members": User.query.count(),
        "invitations": Invitation.query.count(),
        "expired": ExpiredUser.query.count(),
    }


def _display_group_key(identity_id, email, user_id) -> str:
    """Return the key that puts accounts on the same user card.

    • Accounts that share the same `identity_id` are always grouped.
    • If no identity link exists, we *only* group by e-mail when the address
      looks like a real one according to the same regex used by the automatic
      linker.  This prevents users imported from Plex/ABS that have blank or
      placeholder addresses ("None", "", etc.) from being merged together.
    """
    if identity_id:
        return f"id:{identity_id}"
    email = (email or "").strip()
    if EMAIL_RE.fullmatch(email):
        return f"email:{email.lower()}"
    # Fallback to the user record itself → no unintended merging
    return f"user:{user_id}"


def _people_of(users: list[User]) -> list[dict[str, int | str]]:
    """The people behind the accounts of one invitation: the first came first.

    One person can have an account on each server. The accounts are grouped as
    on the Members tab (`_display_group_key`). An account without an identity
    and without an e-mail address goes to the person with the same username.
    """
    keyed = [(_display_group_key(u.identity_id, u.email, u.id), u) for u in users]
    keyed.sort(key=lambda item: (item[0].startswith("user:"), item[1].id))
    people: dict[str, list[User]] = {}
    key_of_name: dict[str, str] = {}
    for key, user in keyed:
        name = user.username.casefold()
        if key.startswith("user:"):
            key = key_of_name.get(name, key)
        key_of_name.setdefault(name, key)
        people.setdefault(key, []).append(user)

    entries = []
    for accounts in sorted(people.values(), key=lambda group: min(u.id for u in group)):
        primary = primary_account(accounts)
        entries.append({"id": primary.id, "name": person_name(primary)})
    return entries


def _sort_groups_by_expiry(keys, order, earliest):
    """Sort group keys by the earliest expiry of each group.

    Linked/multi-account identities collapse into one card, so the cards are
    sorted by their earliest expiry. Then the position does not depend on
    which account row the raw query gave first. "Never expires" (None) cards
    go last when ascending and first when descending. The sort is stable.
    """
    if order == "expires_asc":
        return sorted(keys, key=lambda k: (earliest.get(k) is None, earliest.get(k)))
    if order == "expires_desc":
        with_expiry = [k for k in keys if earliest.get(k) is not None]
        without_expiry = [k for k in keys if earliest.get(k) is None]
        with_expiry.sort(key=lambda k: earliest[k], reverse=True)
        return without_expiry + with_expiry
    return keys


@admin_bp.route("/users/table")
@login_required
def users_table():
    server_id = request.args.get("server")
    order = request.args.get("order", "name_asc")
    query_text = request.args.get("q", "").lower()
    page = max(request.args.get("page", default=1, type=int) or 1, 1)

    # 1. Get only the columns that grouping and sorting need, for all users
    #    that match the filters. This is cheap also for thousands of users.
    q = db.session.query(User.id, User.identity_id, User.email, User.expires)
    if order in ("invited_asc", "invited_desc"):
        # Join with Invitation to get the invited date for sorting
        q = q.outerjoin(Invitation, User.code == Invitation.code)
    if server_id:
        q = q.filter(User.server_id == int(server_id))
    if query_text:
        like_pattern = f"%{query_text}%"
        q = q.filter(
            db.or_(User.username.ilike(like_pattern), User.email.ilike(like_pattern))
        )

    # sorting (User.id is a tie-breaker, so that pages are stable)
    if order == "name_desc":
        q = q.order_by(db.func.lower(User.username).desc(), User.id)
    elif order == "invited_asc":
        q = q.order_by(Invitation.created.asc().nullslast(), User.id)
    elif order == "invited_desc":
        q = q.order_by(Invitation.created.desc().nullslast(), User.id)
    elif order == "expires_asc":
        q = q.order_by(User.expires.asc().nullslast(), User.id)
    elif order == "expires_desc":
        q = q.order_by(User.expires.desc().nullsfirst(), User.id)
    else:
        q = q.order_by(db.func.lower(User.username), User.id)

    # 2. Group the rows into cards. A card keeps the position of its first row.
    position: dict[int, int] = {}
    groups: dict[str, list[int]] = {}
    earliest: dict[str, datetime.datetime] = {}
    for row in q.all():
        if row.id in position:
            continue  # the outer join can give a user two times
        position[row.id] = len(position)
        key = _display_group_key(row.identity_id, row.email, row.id)
        groups.setdefault(key, []).append(row.id)
        if row.expires is not None and (
            key not in earliest or row.expires < earliest[key]
        ):
            earliest[key] = row.expires

    keys = _sort_groups_by_expiry(list(groups), order, earliest)

    # 3. Paginate the cards, not the rows.
    total = len(keys)
    total_pages = max(math.ceil(total / USERS_PAGE_SIZE), 1)
    page = min(page, total_pages)
    offset = (page - 1) * USERS_PAGE_SIZE
    page_keys = keys[offset : offset + USERS_PAGE_SIZE]
    page_ids = [uid for key in page_keys for uid in groups[key]]

    # 4. Load the full rows only for this page. Eager-load the relations that
    #    the cards show, so that the template does not run one query per card.
    users = []
    if page_ids:
        users = (
            User.query.options(db.joinedload(User.server), db.joinedload(User.identity))
            .filter(User.id.in_(page_ids))
            .all()
        )
        users.sort(key=lambda u: position[u.id])

    grouped = _group_users_for_display(users)
    rank = {key: idx for idx, key in enumerate(page_keys)}
    grouped.sort(
        key=lambda u: rank.get(_display_group_key(u.identity_id, u.email, u.id), 0)
    )

    # The status column compares the expiry (naive UTC in the database).
    now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    return render_template(
        "tables/user_card.html",
        users=grouped,
        now=now,
        soon=now + datetime.timedelta(days=7),
        page=page,
        total=total,
        total_pages=total_pages,
        start_index=offset + 1 if grouped else 0,
        end_index=offset + len(grouped),
    )


@admin_bp.route("/user/<int:db_id>", methods=["GET", "POST"])
@login_required
def user_detail(db_id: int):
    """
    • GET  → the person page (admin/user.html); a full page load goes to
      the admin shell, which loads the page for the hash #user/<id>
    • POST → update the e-mail, the expiry or the notes
    """

    user = db.get_or_404(User, db_id)

    if request.method == "POST":
        # Handle per-server expiry updates
        # Only update fields that are actually present in the form to avoid
        # clearing fields that weren't submitted

        # Update the e-mail only if present in form. Wizarr keeps it and does
        # not send it to the media server.
        if "email" in request.form:
            try:
                set_user_email(user, request.form["email"])
            except InvalidEmailError:
                return _invalid_email_response()

        # Update expiry only if present in form
        if "expires" in request.form:
            raw_expires = request.form.get("expires")
            if (
                raw_expires
                and user.expires
                and raw_expires == local_date(user.expires, "%Y-%m-%dT%H:%M")
            ):
                # Unchanged: the input has no UTC offset, so converting it back
                # could pick the wrong hour during the DST fall-back overlap.
                pass
            elif raw_expires:
                # The datetime-local input is rendered in local time, so read
                # it back as local time and store UTC.
                user.expires = local_to_utc(
                    datetime.datetime.fromisoformat(raw_expires)
                )
            else:
                user.expires = None

        # Update notes only if present in form
        if "notes" in request.form:
            user.notes = request.form.get("notes", "")

        # NOTE: We intentionally do NOT update server-specific expiry here.
        # Server-specific expiry in invitation_servers is meant for multi-server invitations
        # where the same user has different expiry dates on different servers.
        # When editing a user's expiry from the UI, we only want to affect this specific
        # user, not future users who might be created from the same invitation code.
        # The server-specific expiry should only be set during invitation creation,
        # not during individual user editing.

        db.session.commit()

        # Close the modal and refresh the user table to preserve filters/sorting
        response = Response("")
        response.headers["HX-Trigger"] = "closeModal, refreshUserTable"
        return response

    # ── GET → the person page (a section of the admin shell) ─────────
    if not request.headers.get("HX-Request"):
        return redirect(url_for(".dashboard") + f"#user/{user.id}")

    from app.services import person_page

    return render_template("admin/user.html", **person_page.context(user))


def _invalid_email_response() -> Response:
    """Show the e-mail error in the user modal and keep the modal open."""
    message = escape(_("Enter a valid email address, or leave the field empty."))
    response = Response(message)
    response.headers["HX-Retarget"] = "#user-email-error"
    response.headers["HX-Reswap"] = "innerHTML"
    return response


@admin_bp.route("/user/<int:db_id>/libraries", methods=["GET"])
@login_required
def user_libraries(db_id: int):
    """Return available libraries for the user's server as JSON."""
    user = db.get_or_404(User, db_id)

    if not user.server:
        return jsonify({"libraries": [], "accessible_libraries": []}), 200

    try:
        # Get all enabled libraries for this server
        libraries = (
            Library.query.filter_by(server_id=user.server.id, enabled=True)
            .order_by(Library.name)
            .all()
        )

        # Get user's current accessible libraries
        # If accessible_libraries column is NULL, user has access to all libraries
        accessible_libraries = user.get_accessible_libraries()

        # Return empty list if None (meaning all libraries accessible)
        if accessible_libraries is None:
            accessible_libraries = []

        logging.info(
            f"Loading libraries for user {user.username} (ID: {db_id}): "
            f"{len(libraries)} total libraries, "
            f"accessible: {accessible_libraries or 'all'}"
        )

        return jsonify(
            {
                "libraries": [{"id": lib.id, "name": lib.name} for lib in libraries],
                "accessible_libraries": accessible_libraries,
            }
        ), 200
    except Exception as exc:
        logging.error(f"Failed to load libraries for user {db_id}: {exc}")
        return jsonify({"error": str(exc)}), 500


@admin_bp.route("/user/<int:db_id>/permissions", methods=["POST"])
@login_required
def update_user_permissions(db_id: int):
    """Update user permissions (downloads, live_tv, camera_upload)."""
    from app.services.media.service import get_client_for_media_server

    user = db.get_or_404(User, db_id)

    if not user.server:
        return Response("User has no associated server", status=400)

    # Get permission type and value from form
    permission_type = request.form.get("permission_type")
    enabled = request.form.get("enabled") == "true"

    if permission_type not in (
        "allow_downloads",
        "allow_live_tv",
        "allow_camera_upload",
    ):
        return Response("Invalid permission type", status=400)

    try:
        # Update database
        setattr(user, permission_type, enabled)
        db.session.commit()

        # Update media server via API (with graceful error handling)
        try:
            client = get_client_for_media_server(user.server)  # type: ignore

            # Use the generic interface - all clients support this now
            user_identifier = (
                user.email if user.server.server_type == "plex" else user.token
            )
            permissions = {
                "allow_downloads": user.allow_downloads or False,
                "allow_live_tv": user.allow_live_tv or False,
                "allow_camera_upload": user.allow_camera_upload or False,
            }

            success = client.update_user_permissions(user_identifier, permissions)
            if not success:
                logging.warning(
                    f"Media server {user.server.server_type} does not support permission updates or update failed"
                )
        except Exception as api_exc:
            # Log but don't fail - database update is more important
            logging.warning(
                f"Could not update permissions on media server for user {user.username}: {api_exc}"
            )

        logging.info(
            f"Updated {permission_type} to {enabled} for user {user.username} (ID: {db_id})"
        )

        response = Response("", status=200)
        response.headers["HX-Trigger"] = "refreshUserTable"
        return response

    except Exception as exc:
        logging.error(f"Failed to update user permissions: {exc}")
        db.session.rollback()
        return Response(f"Failed to update permissions: {exc!s}", status=500)


@admin_bp.route("/user/<int:db_id>/libraries", methods=["POST"])
@login_required
def update_user_libraries(db_id: int):
    """Update user's accessible libraries."""
    from app.services.media.service import get_client_for_media_server

    user = db.get_or_404(User, db_id)

    if not user.server:
        return Response("User has no associated server", status=400)

    try:
        # Get selected library IDs from form
        library_ids = request.form.getlist("library_ids[]")
        logging.info(f"Received library_ids from form: {library_ids}")

        # Convert string IDs to integers
        try:
            library_ids = [int(lid) for lid in library_ids if lid]
        except (ValueError, TypeError):
            library_ids = []

        logging.info(f"Converted to integers: {library_ids}")

        # If no libraries selected, it means "all libraries" (None)
        if not library_ids:
            user.set_accessible_libraries(None)
            library_names = None
        else:
            # Convert IDs to library names
            libraries = Library.query.filter(Library.id.in_(library_ids)).all()
            library_names = [lib.name for lib in libraries]
            logging.info(f"Converted to library names: {library_names}")
            user.set_accessible_libraries(library_names)

        db.session.commit()

        # Update media server via API (with graceful error handling)
        try:
            client = get_client_for_media_server(user.server)  # type: ignore

            # Use the generic interface - all clients support this now
            user_identifier = (
                user.email if user.server.server_type == "plex" else user.token
            )

            success = client.update_user_libraries(user_identifier, library_names)
            if not success:
                logging.warning(
                    f"Media server {user.server.server_type} does not support library updates or update failed"
                )
        except Exception as api_exc:
            # Log but don't fail - database update is more important
            logging.warning(
                f"Could not update library access on media server for user {user.username}: {api_exc}"
            )

        logging.info(
            f"Updated library access for user {user.username} (ID: {db_id}): {library_names or 'all libraries'}"
        )

        response = Response("", status=200)
        response.headers["HX-Trigger"] = "refreshUserTable"
        return response

    except Exception as exc:
        logging.error(f"Failed to update library access: {exc}")
        db.session.rollback()
        return Response(f"Failed to update library access: {exc!s}", status=500)


@admin_bp.post("/invite/scan-libraries")
@login_required
def invite_scan_libraries():
    """Scan libraries for one or multiple selected servers and return grouped checkboxes."""

    from app.models import Library, MediaServer

    # Accept either multi-select checkboxes (server_ids) or legacy single server_id
    ids = request.form.getlist("server_ids") or []
    if not ids and request.form.get("server_id"):
        ids = [request.form.get("server_id")]

    if not ids:
        return (
            '<div class="text-meta font-medium text-danger">No server selected</div>',
            400,
        )

    servers = MediaServer.query.filter(MediaServer.id.in_(ids)).all()
    if not servers:
        return (
            '<div class="text-meta font-medium text-danger">Invalid server(s)</div>',
            400,
        )

    server_libs: dict[int, list[Library]] = {}

    for server in servers:
        try:
            raw, authoritative = scan_libraries_for_server(server)
        except Exception as exc:
            logging.warning("Library scan failed for %s: %s", server.name, exc)
            raw, authoritative = [], False

        # Upsert scanned libraries, preserving each row's enabled flag (the admin's
        # saved default, rendered by the checkbox partial) and invite associations.
        upsert_scanned_libraries(server, raw, authoritative=authoritative)

        # Flush so the temporary changes are visible for listing
        db.session.flush()
        server_libs[server.id] = (
            Library.query.filter_by(server_id=server.id).order_by(Library.name).all()
        )

    db.session.commit()

    return render_template(
        "partials/server_library_picker.html", servers=servers, server_libs=server_libs
    )


@admin_bp.post("/users/link")
@login_required
def link_accounts():
    ids = request.form.getlist("uids")
    if len(ids) < 2 or not link_user_accounts(ids):
        return "", 400

    # Trigger user table refresh to preserve filters/sorting
    response = Response("")
    response.headers["HX-Trigger"] = "refreshUserTable"
    return response


@admin_bp.post("/users/unlink")
@login_required
def unlink_account():
    """Unlink one or more selected user accounts from their shared identity.

    The frontend sends all selected checkboxes named "uids". Accept a list to
    allow bulk-unlink just like the link and delete actions.
    """

    ids = request.form.getlist("uids") or []
    # Fallback for legacy single-param payloads
    single = request.form.get("uid")
    if single:
        ids.append(single)

    # Ensure we have at least one uid to process
    ids = [uid for uid in ids if uid and uid.isdigit()]
    if not ids:
        return "", 400

    users = User.query.filter(User.id.in_(ids)).all()
    if not users:
        return "", 400

    # Track identities that might become orphaned
    identities_to_check = {u.identity_id for u in users if u.identity_id}

    for user in users:
        user.identity = None

    db.session.commit()

    # Clean up orphaned Identity rows
    delete_empty_identities(identities_to_check)
    db.session.commit()

    # Trigger user table refresh to preserve filters/sorting
    response = Response("")
    response.headers["HX-Trigger"] = "refreshUserTable"
    return response


class _KeptAccount(NamedTuple):
    """An account that its media server did not remove."""

    user_id: int
    username: str
    server_name: str
    server_type: str | None
    reason: str


def _kept_account(user: User, reason: str = "") -> _KeptAccount:
    server = user.server
    return _KeptAccount(
        user.id,
        user.username,
        server.name if server else _("Local"),
        server.server_type if server else None,
        reason,
    )


def _delete_accounts(user_ids: list[int]) -> tuple[int, list[_KeptAccount]]:
    """Delete accounts, each one only once its server confirms.

    A server that cannot be reached or refuses the delete keeps the Wizarr row,
    so the account can be found and removed on the next try. Returns the number
    of removed accounts, and each account that was not removed.
    """
    removed = 0
    kept: list[_KeptAccount] = []
    # server id: reason. A try can take the full timeout, so ask a server that
    # does not answer only one time.
    unreachable: dict[int, str] = {}
    for uid in user_ids:
        user = db.session.get(User, uid)
        if user is None:
            continue
        if user.server_id in unreachable and has_remote_account(user):
            kept.append(_kept_account(user, unreachable[user.server_id]))
            continue
        # Read the names now: the rollback expires the row.
        account, server_id = _kept_account(user), user.server_id
        try:
            delete_user(uid, require_remote=True)
            removed += 1
        except Exception as exc:
            db.session.rollback()
            logging.warning(
                "Kept %s on %s, the server did not remove it: %s",
                account.username,
                account.server_name,
                exc,
            )
            account = account._replace(reason=failure_reason(exc))
            if server_is_unreachable(exc):
                unreachable[server_id] = account.reason
            kept.append(account)
    return removed, kept


def _delete_failed_response(
    kept: list[_KeptAccount],
    removed: int = 0,
    *,
    dialog: str = "delete-user-dialog",
    retry: tuple[str, str] = ("admin.process_user_deletion", "server_accounts"),
):
    """Show the accounts that a delete did not remove in a dialog of the page.

    ``dialog`` is a modal() of the page that sent the request. ``retry`` is the
    endpoint for "Try again" and the name of its field.
    """
    endpoint, field = retry
    response = make_response(
        render_template(
            "_partials/delete_failed.html",
            kept=kept,
            removed=removed,
            retry_url=url_for(endpoint),
            retry_field=field,
        )
    )
    response.headers["HX-Retarget"] = f"#{dialog}-body"
    response.headers["HX-Reswap"] = "innerHTML"
    response.headers["HX-Trigger"] = "refreshUserTable"
    return response


def _users_removed_response() -> Response:
    """All accounts are gone: close the dialog and load the table again.

    On the person page, js/pages/person.js opens People on "usersRemoved". Do
    not send closeModal: it would load the deleted person again (404).
    """
    response = Response("")
    response.headers["HX-Trigger"] = "refreshUserTable"
    # After the (empty) swap: js/ui/dialog.js opens a dialog that gets a swap.
    response.headers["HX-Trigger-After-Settle"] = "ui:close-dialog, usersRemoved"
    return response


def _posted_ids(field: str) -> list[int]:
    return [int(value) for value in request.form.getlist(field) if value.isdecimal()]


@admin_bp.post("/users/bulk-delete")
@login_required
def bulk_delete_users():
    removed, kept = _delete_accounts(_posted_ids("uids"))
    if kept:
        return _delete_failed_response(
            kept,
            removed,
            dialog="delete-failed-dialog",
            retry=("admin.bulk_delete_users", "uids"),
        )
    return _users_removed_response()


@admin_bp.post("/users/remove-from-wizarr")
@login_required
def remove_from_wizarr():
    """Remove accounts from Wizarr only. The accounts on the servers stay.

    For people that Wizarr does not have to manage, and the way out for a
    server that is gone. No request goes to the media server, LDAP or a
    companion app. The user sync does not add the accounts again.
    """
    # The names of the fields of the two dialogs that have this action.
    ids = _posted_ids("uids") or _posted_ids("server_accounts")
    if not ids:
        return Response("No accounts selected", status=400)
    for uid in ids:
        forget_user(uid)
    return _users_removed_response()


@admin_bp.post("/users/<int:user_id>/remove-from-server/<int:server_id>")
@login_required
def remove_user_from_server_endpoint(user_id: int, server_id: int):
    """Remove a user from a specific server while preserving other server accounts."""
    from app.services.media.service import remove_user_from_server

    user = db.session.get(User, user_id)
    account = _kept_account(user) if user else None
    try:
        success = remove_user_from_server(user_id, server_id, require_remote=True)
    except Exception as exc:
        db.session.rollback()
        logging.warning(
            "Kept user %s on server %s, the server did not remove it: %s",
            user_id,
            server_id,
            exc,
        )
        assert account is not None  # without a user there is no remote call
        return _delete_failed_response([account._replace(reason=failure_reason(exc))])

    if success:
        # Trigger user table refresh to show updated server badges
        response = Response("")
        response.headers["HX-Trigger"] = "refreshUserTable"
        return response
    # Return error response
    return Response("User or server not found", status=404)


@admin_bp.get("/users/<int:user_id>/enable-modal")
@login_required
def enable_user_modal(user_id: int) -> str:
    """Show the form that enables a disabled account."""
    user = db.get_or_404(User, user_id)
    if not user.server or user.server.server_type not in ENABLE_SERVER_TYPES:
        abort(404)

    # Start with the expiry date of the account while it is still valid.
    now = datetime.datetime.now(datetime.UTC)
    expires = user.expires and user.expires.replace(tzinfo=datetime.UTC)
    if not expires or expires <= now:
        expires = now + datetime.timedelta(days=30)
    return render_template(
        "_partials/enable_user_modal.html",
        user=user,
        expires=expires,
        no_expiry=user.expires is None,
    )


@admin_bp.post("/users/<int:user_id>/enable")
@login_required
def enable_user_account(user_id: int) -> Response:
    """Enable a disabled account, with a new expiry date or without one."""
    user = db.get_or_404(User, user_id)
    try:
        enable_account(user, _posted_expiry())
    except EnableAccountError as exc:
        alert = get_template_attribute("components/alert.html", "alert")
        response = Response(alert(str(exc), "danger"))
        response.headers["HX-Retarget"] = "#enable-error"
        response.headers["HX-Reswap"] = "innerHTML"
        return response

    # The person page loads again, and the dialog goes with the old page.
    response = Response("")
    response.headers["HX-Trigger"] = "closeModal, refreshUserTable"
    return response


def _posted_expiry() -> datetime.datetime | None:
    """Read the expiry date from the enable form. None is "No expiry date".

    An empty or wrong date is an error: it must not mean "No expiry date".
    """
    if request.form.get("no_expiry"):
        return None
    try:
        # The datetime-local input has the local time of Wizarr.
        return local_to_utc(
            datetime.datetime.fromisoformat(request.form.get("expires", ""))
        )
    except (ValueError, OverflowError):
        raise EnableAccountError(
            _('Choose an expiry date, or select "No expiry date".')
        ) from None


@admin_bp.get("/users/<int:user_id>/delete-modal")
@login_required
def delete_user_modal(user_id: int):
    """Show the delete user confirmation modal."""
    # Find the user and all their accounts (if grouped by identity)
    user = db.get_or_404(User, user_id)

    # Get all accounts for this user (via identity or just the user itself)
    if user.identity_id:
        # User is part of an identity - get all accounts for this identity
        accounts = User.query.filter_by(identity_id=user.identity_id).all()
        display_name = user.identity.primary_username or user.username
        user_email = user.identity.primary_email or user.email
    else:
        # Standalone user
        accounts = [user]
        display_name = user.username
        user_email = user.email

    return render_template(
        "_partials/delete_user_modal.html",
        accounts=accounts,
        display_name=display_name,
        user_email=user_email,
    )


@admin_bp.post("/users/process-deletion")
@login_required
def process_user_deletion():
    """Process the user deletion based on selected server accounts."""
    selected_accounts = _posted_ids("server_accounts")

    if not selected_accounts:
        return Response("No accounts selected", status=400)

    # Remove users from their respective servers
    removed, kept = _delete_accounts(selected_accounts)
    if kept:
        return _delete_failed_response(kept, removed)
    return _users_removed_response()


@admin_bp.get("/users/<int:user_id>/reset-password-modal")
@login_required
def reset_password_modal(user_id: int):
    """Show the password reset link modal with option to generate or view existing token."""
    from datetime import UTC, datetime

    user = db.get_or_404(User, user_id)

    # Check for existing valid (unused and not expired) tokens
    existing_token = (
        PasswordResetToken.query.filter_by(user_id=user.id, used=False)
        .filter(PasswordResetToken.expires_at > datetime.now(UTC))
        .order_by(PasswordResetToken.created_at.desc())
        .first()
    )

    # Validate the token is still valid
    if existing_token and existing_token.is_valid():
        # Token exists and is valid - show it
        reset_path = f"/reset/{existing_token.code}"
        reset_url = public_link(reset_path, request.url_root)
        expires_at = existing_token.expires_at.strftime("%Y-%m-%d %H:%M UTC")

        return render_template(
            "modals/password-reset-link.html",
            username=user.username,
            reset_url=reset_url,
            code=existing_token.code,
            expires_at=expires_at,
            has_token=True,
        )
    # No valid token - show generate button
    return render_template(
        "modals/password-reset-link.html",
        username=user.username,
        user_id=user.id,
        has_token=False,
    )


@admin_bp.post("/users/<int:user_id>/generate-reset-link")
@login_required
def generate_reset_link(user_id: int):
    """Generate a new password reset token and return the updated modal."""
    import traceback

    from app.services.password_reset import create_reset_token

    user = db.get_or_404(User, user_id)

    try:
        token = create_reset_token(user.id)
        if not token:
            return render_template(
                "modals/password-reset-link.html",
                error="Failed to create password reset token",
                username=user.username,
                user_id=user.id,
                has_token=False,
            ), 500

        # Generate the full reset URL
        reset_path = f"/reset/{token.code}"
        reset_url = public_link(reset_path, request.url_root)

        # Format expiry time
        expires_at = token.expires_at.strftime("%Y-%m-%d %H:%M UTC")

        return render_template(
            "modals/password-reset-link.html",
            username=user.username,
            reset_url=reset_url,
            code=token.code,
            expires_at=expires_at,
            has_token=True,
        )

    except Exception as e:
        logging.error("Error creating reset token for user %s: %s", user_id, str(e))
        logging.error(
            "Traceback for user %s (username: %s):\n%s",
            user_id,
            user.username,
            traceback.format_exc(),
        )
        return render_template(
            "modals/password-reset-link.html",
            error="Internal server error",
            username=user.username,
            user_id=user.id,
            has_token=False,
        ), 500


# Helper: group and enrich users for display
def _group_users_for_display(user_list):
    """Collapse multiple User rows into primary cards.

    The grouping rules are in `_display_group_key`. The cards keep the order
    of the first row of each group in `user_list`.
    """

    groups: dict[str, list] = {}
    for u in user_list:
        groups.setdefault(_display_group_key(u.identity_id, u.email, u.id), []).append(
            u
        )

    # Get the invitation dates for all invite codes in one query, not one
    # query per user. For a code that more than one invitation has, use the
    # first invitation (lowest id), as the old per-user .first() lookup did.
    codes = {u.code for u in user_list if u.code and u.code not in _PLACEHOLDER_CODES}
    invited_by_code: dict[str, datetime.datetime] = {}
    if codes:
        rows = (
            db.session.query(Invitation.code, Invitation.created)
            .filter(Invitation.code.in_(codes))
            .order_by(Invitation.id)
        )
        for inv_code, created in rows:
            invited_by_code.setdefault(inv_code, created)

    cards = []
    for lst in groups.values():
        primary = primary_account(lst)
        photo = next((a.photo for a in lst if a.photo), None)
        expire_dates = [a.expires for a in lst if a.expires]
        expires = min(expire_dates) if expire_dates else None
        code = next(
            (a.code for a in lst if a.code and a.code not in _PLACEHOLDER_CODES), ""
        )
        allow_sync = any(getattr(a, "allowSync", False) for a in lst)

        # Get the invitation date from the earliest invite code
        invited_dates = [
            invited_by_code[a.code] for a in lst if invited_by_code.get(a.code)
        ]
        invited_date = min(invited_dates) if invited_dates else None

        primary.accounts = lst
        # photo and code are mapped columns. Set them as committed values, so
        # that the session does not see a change and never writes them back
        # (an autoflush would send an UPDATE and lock the SQLite database).
        set_committed_value(primary, "photo", photo or primary.photo)
        set_committed_value(primary, "code", code)
        primary.earliest_expires = expires
        primary.allowSync = allow_sync
        primary.invited_date = invited_date
        # Note: allow_downloads and allow_live_tv are properties - no need to set them
        cards.append(primary)
    return cards


@admin_bp.route("/user/<int:db_id>/details")
@login_required
def user_details_modal(db_id: int):
    """The old user details modal is now the person page."""
    db.get_or_404(User, db_id)
    return redirect(url_for(".user_detail", db_id=db_id))


# ──────────────────────────────────────────────────────────────────────
# Identity nickname editor


@admin_bp.route("/identity/<int:identity_id>", methods=["GET", "POST"])
@login_required
def edit_identity(identity_id):
    """Create / update a nickname for an Identity row via HTMX modal."""
    from app.models import Identity

    identity = db.get_or_404(Identity, identity_id)
    return _nickname_editor(
        identity, url_for("admin.edit_identity", identity_id=identity.id)
    )


@admin_bp.route("/user/<int:user_id>/nickname", methods=["GET", "POST"])
@login_required
def edit_user_nickname(user_id):
    """Nickname editor for any user, including one with no Identity yet.

    Identities are only created automatically when two accounts share an
    email, so a user with a single account has nowhere to keep a nickname.
    Saving a nickname gives that user an Identity; opening the editor or
    saving an empty name does not.
    """
    from app.models import Identity

    user = db.get_or_404(User, user_id)
    identity = user.identity or Identity(
        primary_email=user.email, primary_username=user.username
    )
    return _nickname_editor(
        identity,
        url_for("admin.edit_user_nickname", user_id=user.id),
        user=user,
    )


def _nickname_editor(identity, form_action, user=None):
    if request.method == "POST":
        nickname = request.form.get("nickname", "").strip() or None
        if identity.id is not None or nickname:
            identity.nickname = nickname
            if user is not None and user.identity is None:
                user.identity = identity
                db.session.add(identity)
            db.session.commit()

        # Close the modal and refresh the user table to preserve filters/sorting
        response = Response("")
        response.headers["HX-Trigger"] = "closeModal, refreshUserTable"
        return response

    # GET → return modal form
    return render_template(
        "modals/edit-identity.html", identity=identity, form_action=form_action
    )


# HTMX endpoint for latest accepted invitations card
@admin_bp.route("/accepted-invites-card")
@login_required
def accepted_invites_card():
    """Return a paginated card with the most recent accepted invitations."""

    page = request.args.get("page", default=1, type=int) or 1
    page = max(page, 1)

    server_count = MediaServer.query.count()
    per_page = max(server_count * 3, 3)

    # --- build a sub-query that also covers multi-server invites -------------
    # For invites that target multiple servers, the ``Invitation.used`` flag
    # reflects the *primary* invite only.  To catch per-server acceptances we
    # fall back to the association table and treat any row with
    # ``invitation_servers.used = True`` as an acceptance.
    from sqlalchemy import or_, select

    # ``Invitation.used`` covers the common case.  For the association table we
    # gather the *invite_id* values that are marked used.
    # Build a *select()* of invite IDs that were accepted via the
    # ``invitation_servers`` association table.  Using an explicit *select()*
    # avoids SQLAlchemy 2.x warnings about implicit coercion of Subquery
    # objects when used inside ``IN ( ... )`` clauses.
    used_invite_ids = select(invitation_servers.c.invite_id).where(
        invitation_servers.c.used.is_(True)
    )

    # Query user-invitation pairs with proper timestamp ordering
    # This ensures pagination counts actual displayed entries, not just invitations
    # Use the invitation_users.used_at timestamp (individual user's acceptance time)
    # instead of Invitation.used_at (first acceptance time) to properly handle
    # unlimited invitations where multiple users can use the same invite code

    user_invite_pairs = (
        db.session.query(
            User.id,
            invitation_users.c.used_at.label("joined_at"),
        )
        .join(invitation_users, User.id == invitation_users.c.user_id)
        .join(Invitation, Invitation.id == invitation_users.c.invite_id)
        .filter(or_(Invitation.used.is_(True), Invitation.id.in_(used_invite_ids)))
    )

    # Count in SQL and load only the rows of the current page.
    total = user_invite_pairs.count()

    if total == 0:
        page = 1
        total_pages = 1
        offset = 0
        recent_users = []
    else:
        total_pages = max(math.ceil(total / per_page), 1)
        page = min(page, total_pages)
        offset = (page - 1) * per_page
        paginated_pairs = (
            user_invite_pairs.order_by(
                invitation_users.c.used_at.desc(), User.id.desc()
            )
            .offset(offset)
            .limit(per_page)
            .all()
        )

        # Load full User objects for the paginated results
        user_ids = [pair.id for pair in paginated_pairs]
        recent_users = (
            User.query.filter(User.id.in_(user_ids))
            .options(db.joinedload(User.server))
            .all()
        )

        # Create a dict to attach timestamps and sort users to match the pagination order
        timestamps = {pair.id: pair.joined_at for pair in paginated_pairs}
        user_order = {pair.id: idx for idx, pair in enumerate(paginated_pairs)}
        recent_users.sort(key=lambda u: user_order.get(u.id, 999))
        for user in recent_users:
            user.joined_at = timestamps.get(user.id)

    start_index = offset + 1 if total else 0
    end_index = offset + len(recent_users)

    return render_template(
        "admin/accepted_invites_card.html",
        recent_users=recent_users,
        page=page,
        per_page=per_page,
        total=total,
        total_pages=total_pages,
        start_index=start_index,
        end_index=end_index,
        server_count=server_count,
    )


# HTMX endpoint for server health card
@admin_bp.route("/server-health-card")
@login_required
def server_health_card():
    """Return a card showing health status of all media servers."""
    try:
        # Get the health data in-process. An HTTP request back to this server
        # used a second worker thread, and it kept running after a timeout.
        from app.services.media.service import get_all_server_health

        all_stats = get_all_server_health()
        sessions = get_now_playing_all_servers()

        # The health dict has int server ids as keys. Use string keys for the
        # session counts, so that int and str ids give the same key.
        active_counts = defaultdict(int)
        transcoding_counts = defaultdict(int)
        for session in sessions:
            server_key = session.get("server_id")
            if server_key is None:
                continue
            key = str(server_key)
            active_counts[key] += 1
            transcoding_info = session.get("transcoding_info") or {}
            if isinstance(transcoding_info, dict) and transcoding_info.get(
                "is_transcoding"
            ):
                transcoding_counts[key] += 1

        server_health = []

        for server_id, stats in all_stats.items():
            # ----------------------
            # Improved offline detection: even if no explicit "error" key
            # an unreachable REST backend returns *empty* server_stats.  We
            # therefore mark the server online only when we have *some*
            # server_stats content in addition to the absence of "error".
            # ----------------------

            server_stats = stats.get("server_stats", {}) or {}
            user_stats = stats.get("user_stats", {}) or {}

            is_online = ("error" not in stats) and bool(server_stats)
            server_key = str(server_id)

            server_info = {
                "id": server_id,
                "name": stats.get("server_name", "Unknown"),
                "type": stats.get("server_type", "unknown"),
                "online": is_online,
                "error": stats.get("error", None),
            }

            if is_online:
                active_sessions = active_counts.get(
                    server_key, user_stats.get("active_sessions", 0)
                )
                transcoding_sessions = transcoding_counts.get(
                    server_key, server_stats.get("transcoding_sessions", 0)
                )

                server_info.update(
                    {
                        "version": server_stats.get("version", "Unknown"),
                        "active_sessions": active_sessions,
                        "transcoding": transcoding_sessions,
                        "total_users": user_stats.get("total_users", 0),
                    }
                )

            server_health.append(server_info)

        # Sort by online status and name
        server_health.sort(key=lambda x: (not x["online"], x["name"]))

        response = make_response(
            render_template(
                "admin/server_health_card.html", servers=server_health, success=True
            )
        )
        # "Needs you" reads only the cached health: load it again now.
        response.headers["HX-Trigger"] = "serverHealthChecked"
        return response

    except Exception as e:
        return render_template(
            "admin/server_health_card.html", success=False, error=f"Error: {e!s}"
        )


@admin_bp.route("/expired-users/table")
@login_required
def expired_users_table():
    """Return the expired-users history, one chunk at a time.

    Without ``offset`` (or with 0) the route returns the full card with the
    first chunk. With a positive ``offset`` it returns only the next rows and
    a new "show more" button, which the old button replaces.
    """
    offset = max(request.args.get("offset", default=0, type=int) or 0, 0)
    rows_only = offset > 0
    try:
        total = ExpiredUser.query.count()
        expired_users = (
            ExpiredUser.query.options(db.joinedload(ExpiredUser.server))
            .order_by(ExpiredUser.deleted_at.desc(), ExpiredUser.id.desc())
            .offset(offset)
            .limit(EXPIRED_USERS_PAGE_SIZE)
            .all()
        )
        next_offset = offset + len(expired_users)
        return render_template(
            "tables/expired_user_card.html",
            expired_users=expired_users,
            total=total,
            next_offset=next_offset if next_offset < total else None,
            rows_only=rows_only,
        )
    except Exception as e:
        logging.error(f"Failed to get expired users: {e}")
        return render_template(
            "tables/expired_user_card.html",
            expired_users=[],
            total=0,
            next_offset=None,
            rows_only=rows_only,
            error=str(e),
        )


@admin_bp.route("/expiring-users/table")
@login_required
def expiring_users_table():
    """Return a table of users expiring within the next week."""
    try:
        expiring_users = get_expiring_this_week_users()
        return render_template(
            "tables/expiring_user_card.html", expiring_users=expiring_users
        )
    except Exception as e:
        logging.error(f"Failed to get expiring users: {e}")
        return render_template(
            "tables/expiring_user_card.html", expiring_users=[], error=str(e)
        )


@admin_bp.post("/hx/users/sync")
@login_required
def sync_users():
    """Sync users from media servers when the local copy is old.

    The Users page calls this route on each visit (a POST, because a sync
    writes to the database). The service syncs a server only when its last
    sync is older than the maximum age, or when the request has ``force=1``
    (the "Sync" button). The response sends the ``refreshUserTable`` trigger
    only when a sync ran, so the table does not render again when nothing
    changed.
    """
    from app.services.media.service import sync_users as sync_media_users

    force = request.values.get("force", "").lower() in ("1", "true", "yes", "on")
    try:
        server_id = request.values.get("server")

        if server_id:
            srv = db.session.get(MediaServer, int(server_id))
            synced = bool(srv) and sync_media_users(srv, force=force)
        else:
            synced = sync_media_users(force=force)

        response = Response("", status=200)
        if synced:
            response.headers["HX-Trigger"] = "refreshUserTable"
        return response
    except Exception as exc:
        logging.error("sync users failed: %s", exc)
        return (
            '{"status": "error", "message": "Sync failed"}',
            500,
            {"Content-Type": "application/json"},
        )


@admin_bp.route("/activity")
@login_required
def activity():
    return redirect(url_for("activity.activity_dashboard"))

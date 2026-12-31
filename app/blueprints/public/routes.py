from pathlib import Path
from typing import Any, cast

import structlog
from flask import (
    Blueprint,
    Response,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_babel import gettext as _

from app.extensions import db, limiter
from app.models import Invitation, MediaServer, Settings, User, invitation_servers
from app.services import email as guest_email
from app.services import password_rules, plex_join
from app.services.invitation_flow.summary import InviteSummary
from app.services.invitation_flow.workflows import INVITE_TEMPLATE
from app.services.invites import (
    Guest,
    claim_invitation,
    is_invite_valid,
    release_invitation,
    resume_place,
    servers_done,
)
from app.services.link_preview import is_chat_app
from app.services.media.jellyfin import login_screen_policy
from app.services.media.plex import (
    PlexInvitationError,
    handle_oauth_token,
    oauth_account,
)

public_bp = Blueprint("public", __name__)

# The Plex step of a mixed invite (POST /join) records the Plex user that it
# created (see app/services/plex_join.py). The password step at
# /j/<code>/password creates accounts on the other servers only for that user.
PLEX_JOIN_SESSION_KEY = plex_join.SESSION_KEY


def _media_permission_flags(invitation: Invitation, server: MediaServer) -> dict:
    return {
        "allow_downloads": bool(getattr(invitation, "allow_downloads", False))
        or bool(getattr(server, "allow_downloads", False)),
        "allow_live_tv": bool(getattr(invitation, "allow_live_tv", False))
        or bool(getattr(server, "allow_live_tv", False)),
        "allow_mobile_uploads": bool(getattr(invitation, "allow_mobile_uploads", False))
        or bool(getattr(server, "allow_mobile_uploads", False)),
    }


def _apply_safe_media_user_policy(
    client, user_id: str, invitation: Invitation, server: MediaServer
) -> dict:
    permissions = _media_permission_flags(invitation, server)
    current_policy = client.get(f"/Users/{user_id}").json().get("Policy", {})
    current_policy.update(
        {
            "IsAdministrator": False,
            "EnableContentDeletion": False,
            "EnableContentDeletionFromFolders": [],
            "EnableContentDownloading": permissions["allow_downloads"],
            "EnableLiveTvAccess": permissions["allow_live_tv"],
            "EnableLiveTvManagement": False,
            "AllowCameraUpload": permissions["allow_mobile_uploads"],
            "EnablePublicSharing": False,
            "AllowSharingPersonalItems": False,
            "EnableSubtitleManagement": False,
            "EnableRemoteControlOfOtherUsers": False,
        }
    )

    max_sessions = getattr(invitation, "max_active_sessions", None)
    if server.server_type == "jellyfin" and max_sessions is not None:
        current_policy["MaxActiveSessions"] = max_sessions
    current_policy.update(login_screen_policy(server))

    client.set_policy(user_id, current_policy)
    return permissions


# ─── Landing “/” ──────────────────────────────────────────────────────────────
@public_bp.route("/")
def root():
    # check if admin_username exists
    admin_setting = Settings.query.filter_by(key="admin_username").first()
    if not admin_setting:
        return redirect("/setup/")  # installation wizard
    return redirect("/admin")


# ─── Favicon ─────────────────────────────────────────────────────────────────
@public_bp.route("/favicon.ico")
def favicon():
    return send_from_directory(
        public_bp.root_path.replace("blueprints/public", "static"),
        "favicon.ico",
        mimetype="image/vnd.microsoft.icon",
    )


# ─── Invite link  /j/<code> ─────────────────────────────────────────────────
@public_bp.route("/j/<code>")
@limiter.limit("50 per minute")
def invite(code):
    from app.services.invitation_flow import InvitationFlowManager

    manager = InvitationFlowManager()
    if is_chat_app(request.user_agent.string):
        name = manager.name_before_steps(code)
        if name is not None:
            # The steps need the session cookie, which most chat apps drop.
            page = render_template("link-preview.html", code=code, preview_name=name)
            return page, {"Cache-Control": "private"}
    result = manager.process_invitation_display(code)
    return result.to_flask_response()


# ─── Authentik account  /j/<code>/authentik and /join/authentik ─────────────
@public_bp.route("/j/<code>/authentik", methods=["POST"])
@limiter.limit("10 per minute")
def authentik_start(code):
    """The guest continues: get the single-use Authentik invitation."""
    from app.services.invitation_flow import InvitationFlowManager

    return InvitationFlowManager().start_authentik(code).to_flask_response()


@public_bp.route("/join/authentik")
@limiter.limit("20 per minute")
def authentik_return():
    """Authentik sends the browser here at the end of the enrollment flow.

    This proves nothing: the invite page asks Authentik.
    """
    from app.services.invite_code_manager import InviteCodeManager

    code = InviteCodeManager.get_invite_code()
    if not code:
        return redirect(url_for("public.enter_invite_code"))
    return redirect(url_for("public.invite", code=code))


# ─── Plex OAuth return target  /plex/callback ───────────────────────────────
@public_bp.route("/plex/callback")
@limiter.limit("50 per minute")
def plex_callback():
    """Page Plex forwards the browser back to once the user has signed in.

    The invite page hands Plex a ``forwardUrl`` pointing here so the browser
    leaves app.plex.tv by itself. Usually the window that started the sign-in is
    still open and polling; it finishes the sign-in and closes this popup. When
    that window is hidden or gone - the normal outcome on mobile, where the
    sign-in window is a whole tab and the one behind it may be discarded - this
    page finishes the sign-in instead, using state left in localStorage. It never
    closes itself. It needs no session and reads no invitation rows.
    """
    name_setting = Settings.query.filter_by(key="server_name").first()
    return render_template(
        "plex-oauth-callback.html",
        server_name=name_setting.value if name_setting else "Wizarr",
    )


# ─── Unified invitation processing ─────────────────────────────────────────
@public_bp.route("/invitation/process", methods=["POST"])
@limiter.limit("20 per minute")
def process_invitation():
    """Unified route for processing all invitation types"""
    from app.services.invitation_flow import InvitationFlowManager

    manager = InvitationFlowManager()
    form_data = request.form.to_dict()
    result = manager.process_invitation_submission(form_data)
    return result.to_flask_response()


# ─── GET /join  (Page where users type an invite code) ─────────────────────
@public_bp.route("/join", methods=["GET"])
@limiter.limit("20 per minute")
def enter_invite_code():
    """Show the code form. Send a valid code to the normal invite flow."""
    code = (request.args.get("code") or "").strip()
    if not code:
        return render_template("enter-invite-code.html")

    valid, message = is_invite_valid(code)
    if not valid:
        return render_template("enter-invite-code.html", code=code, error=message), 404
    return redirect(url_for("public.invite", code=code))


def _plex_login_error(code: str, message: str, status: int = 200):
    """Show the Plex sign-in page of the invitation again, with an error."""
    name_setting = Settings.query.filter_by(key="server_name").first()
    return (
        render_template(
            INVITE_TEMPLATE,
            join_method="plex",
            server_name=name_setting.value if name_setting else None,
            code=code,
            code_error=message,
        ),
        status,
    )


def _plex_servers_used(
    invitation: Invitation, server_ids: list[int], guest: Guest
) -> bool:
    """True when a limited invitation is used on all these Plex servers.

    With a number of people: when *guest* has used it on all of them.
    """
    if invitation.max_people:
        return servers_done(invitation, guest).issuperset(server_ids)
    if invitation.unlimited:
        return False
    used = (
        db.session.execute(
            db.select(invitation_servers.c.used).where(
                invitation_servers.c.invite_id == invitation.id,
                invitation_servers.c.server_id.in_(server_ids),
            )
        )
        .scalars()
        .all()
    )
    return bool(used) and all(used)


def _returning_plex_user(
    invitation: Invitation, server_ids: list[int], token: str
) -> User | None:
    """The Plex user of this invitation that has the Plex account of *token*."""
    _username, email = oauth_account(token)
    if not email:
        return None
    return (
        User.query.filter(
            User.server_id.in_(server_ids),
            db.func.lower(User.code) == invitation.code.lower(),
            User.email == email,
        )
        .order_by(User.id.desc())
        .first()
    )


# ─── POST /join  (Legacy Plex OAuth route - kept for compatibility) ────────
@public_bp.route("/join", methods=["POST"])
@limiter.limit("20 per minute")
def join():
    code = request.form.get("code")
    token = request.form.get("token")

    invitation = None
    if code:
        invitation = Invitation.query.filter(
            db.func.lower(Invitation.code) == code.lower()
        ).first()
    valid, msg = (
        is_invite_valid(code) if code else (False, "No invitation code provided")
    )
    if not valid:
        # Resolve server name for rendering error
        from app.services.server_name_resolver import resolve_invitation_server_name

        # Try to get servers from invitation for error display
        servers = []
        if invitation and invitation.servers:
            servers = list(invitation.servers)
        elif invitation and invitation.server:
            servers = [invitation.server]

        server_name = resolve_invitation_server_name(servers)

        return (
            render_template(
                INVITE_TEMPLATE,
                join_method="plex",
                server_name=server_name,
                code=code,
                code_error=msg,
            ),
            404,
        )

    # A Plex sign-in does not go past the Authentik account.
    from app.services.invitation_flow import InvitationFlowManager

    if invitation and InvitationFlowManager().needs_authentik(invitation):
        return redirect(url_for("public.invite", code=code))

    # Get the appropriate server for this invitation
    server = None
    if invitation:
        # Prioritize new many-to-many relationship
        if hasattr(invitation, "servers") and invitation.servers:
            # For legacy /join route, prioritize Plex servers first (backward compatibility)
            plex_servers = [s for s in invitation.servers if s.server_type == "plex"]
            server = plex_servers[0] if plex_servers else invitation.servers[0]
        # Fallback to legacy single server relationship
        elif invitation.server:
            server = invitation.server

    # Final fallback to any server (maintain existing behavior)
    if not server:
        server = MediaServer.query.first()
    server_type = server.server_type if server else None

    from flask import current_app

    if server_type == "plex":
        plex_user = None
        # run Plex OAuth invite immediately (blocking – we need the DB row afterwards)
        if token and code:
            if invitation is None:
                return render_template("invalid-invite.html"), 404
            plex_server_ids = [
                s.id for s in invitation.servers if s.server_type == "plex"
            ] or [server.id]
            setup_error = _(
                "There was an issue setting up your access. Please contact your server admin."
            )

            guest = Guest.of(None, None)
            if invitation.max_people:
                try:
                    username, email = oauth_account(token)
                except Exception as e:
                    structlog.get_logger().error(
                        "Unexpected error during Plex OAuth", code=code, error=str(e)
                    )
                    return _plex_login_error(code, setup_error)
                guest = Guest.of(username, email)

            if _plex_servers_used(invitation, plex_server_ids, guest):
                # The Plex step of this limited invite is done. The same Plex
                # account can continue to the next step, also in a new browser.
                try:
                    plex_user = _returning_plex_user(invitation, plex_server_ids, token)
                except Exception as e:
                    structlog.get_logger().error(
                        "Unexpected error during Plex OAuth", code=code, error=str(e)
                    )
                    return _plex_login_error(code, setup_error)
                if plex_user is None:
                    return _plex_login_error(
                        code, _("This invitation has already been used."), 409
                    )
                if invitation.max_people:
                    resume_place(invitation, guest)
            else:
                # Only one redemption of a limited invitation may share the Plex
                # servers. handle_oauth_token marks each server that it shares.
                claim = claim_invitation(
                    invitation, plex_server_ids, guest, proven=True
                )
                if claim is None:
                    return _plex_login_error(
                        code,
                        _("This invitation is being used right now. Try again later."),
                        409,
                    )
                try:
                    # The User rows and the share use the code as the invitation
                    # stores it, whatever case the invitee typed.
                    plex_user_ids = handle_oauth_token(
                        current_app, token, invitation.code
                    )
                except PlexInvitationError as e:
                    structlog.get_logger().error(
                        "Plex invitation failed", code=code, error=e.message
                    )
                    return _plex_login_error(code, setup_error)
                except Exception as e:
                    structlog.get_logger().error(
                        "Unexpected error during Plex OAuth", code=code, error=str(e)
                    )
                    return _plex_login_error(code, setup_error)
                finally:
                    release_invitation(invitation, plex_server_ids, claim)
                if plex_user_ids:
                    plex_user = db.session.get(User, plex_user_ids[0])

        if plex_user is None:
            # No Plex sign-in: nothing was shared, so the next steps stay closed.
            plex_join.forget()
            return redirect(url_for("public.invite", code=code))

        # Determine if there are additional servers attached to the invite
        extra = [
            s
            for s in (invitation.servers if invitation else [])
            if s.server_type != "plex"
        ]

        if extra:
            # Stash the token & email lookup hint in session so we can provision others later
            session["invite_code"] = code
            session["invite_token"] = token
            plex_join.record(invitation.code if invitation else code or "", plex_user)
            return redirect(url_for("public.password_prompt", code=code))

        # No other servers → continue to wizard as before
        session["wizard_access"] = code
        return redirect(url_for("wizard.start"))
    if server_type in (
        "jellyfin",
        "emby",
        "audiobookshelf",
        "romm",
        "kavita",
        "komga",
    ):
        from app.services.join_email import join_form

        # Get server name for the invitation using the new resolver if available
        try:
            from app.services.server_name_resolver import resolve_invitation_server_name

            servers = []
            if invitation and invitation.servers:
                servers = list(invitation.servers)
            elif invitation and invitation.server:
                servers = [invitation.server]
            elif server:
                servers = [server]

            server_name = resolve_invitation_server_name(servers)
        except ImportError:
            # Fallback to legacy approach if resolver not available
            name_setting = Settings.query.filter_by(key="server_name").first()
            server_name = name_setting.value if name_setting else "Media Server"

        form = join_form(invitation, servers)
        form.code.data = code
        return render_template(
            INVITE_TEMPLATE,
            join_method="form",
            code=code,
            server_type=server_type,
            server_name=server_name,
            invite=InviteSummary(invitation, servers) if invitation else None,
            form=form,
        )

    # fallback if server_type missing/unsupported
    return render_template("invalid-invite.html", error="Configuration error.")


@public_bp.route("/health", methods=["GET"])
def health():
    # If you need to check DB connectivity, do it here.
    return jsonify(status="ok"), 200


def _cinema_poster_servers(code: str | None) -> list[MediaServer]:
    """Servers to take join-page posters from, in order of preference.

    The ``cinema_posters_source`` setting picks them: empty for the first
    server, ``invite`` for the servers on the visitor's invite, or a server id.
    Invite mode returns nothing without a valid code, so the endpoint never
    falls back to a server the visitor wasn't invited to.
    """
    setting = Settings.query.filter_by(key="cinema_posters_source").first()
    source = (setting.value or "").strip() if setting else ""

    if source == "invite":
        if not code or not is_invite_valid(code)[0]:
            return []
        invitation = Invitation.query.filter(
            db.func.lower(Invitation.code) == code.lower()
        ).first()
        if invitation is None:
            return []
        servers = list(invitation.servers)
        if not servers and invitation.server is not None:
            servers = [invitation.server]
        return servers

    if source.isdigit():
        server = db.session.get(MediaServer, int(source))
        if server is not None:
            return [server]

    first = MediaServer.query.order_by(MediaServer.id).first()
    return [first] if first else []


@public_bp.route("/cinema-posters")
def cinema_posters():
    """Get movie poster URLs for cinema background display."""
    try:
        import time

        from flask import current_app

        from app.services.media.service import get_client_for_media_server

        cache_duration = 1800  # 30 minutes
        cache = current_app.config.setdefault("POSTER_CACHE", {})

        for server in _cinema_poster_servers(request.args.get("code")):
            # Keyed per server so one server's posters are never served for another
            cache_key = f"cinema_posters:{server.id}"
            cached_entry = cache.get(cache_key)
            if (
                cached_entry
                and (time.time() - cached_entry["timestamp"]) < cache_duration
            ):
                return jsonify(cached_entry["data"])

            client = get_client_for_media_server(server)
            if not hasattr(client, "get_movie_posters"):
                continue

            poster_urls = client.get_movie_posters(limit=80)
            cache[cache_key] = {"data": poster_urls, "timestamp": time.time()}
            return jsonify(poster_urls)

        return jsonify([])

    except Exception as e:
        import logging

        logging.warning(f"Failed to fetch cinema posters: {e}")
        return jsonify([])


@public_bp.route("/static/manifest.json")
def manifest():
    """Serve the PWA manifest file with correct content type"""
    return send_from_directory(
        Path(current_app.root_path) / "static",
        "manifest.json",
        mimetype="application/manifest+json",
    )


# ─── Password prompt for multi-server invites ───────────────────────────────


def _server_used(invitation: Invitation, server: MediaServer, plex_user: User) -> bool:
    if invitation.max_people:
        guest = Guest.of(plex_user.username, plex_user.email)
        return server.id in servers_done(invitation, guest)
    return bool(
        db.session.execute(
            db.select(invitation_servers.c.used).where(
                invitation_servers.c.invite_id == invitation.id,
                invitation_servers.c.server_id == server.id,
            )
        ).scalar()
    )


def _has_account(invitation: Invitation, server: MediaServer, plex_user: User) -> bool:
    """True when the Plex user already has an account on the server from this invite."""
    return (
        User.query.filter(
            User.server_id == server.id,
            db.func.lower(User.code) == invitation.code.lower(),
            User.username == plex_user.username,
        ).first()
        is not None
    )


def _password_step(
    code: str,
) -> tuple[tuple[Invitation, User, list[MediaServer]] | None, str | None]:
    """Check that this browser may use the password step of this invite.

    Returns ``((invitation, plex_user, servers), None)`` when it may, where
    ``servers`` are the non-Plex servers still to provision. Otherwise returns
    ``(None, reason)``.
    """
    valid, message = is_invite_valid(code)
    if not valid:
        return None, message
    invitation = Invitation.query.filter(
        db.func.lower(Invitation.code) == code.lower()
    ).first()

    plex_user = plex_join.recorded_user(invitation)
    if plex_user is None:
        return None, "No Plex sign-in for this invite in this session"

    servers = [
        s
        for s in invitation.servers
        if s.server_type != "plex"
        and not _has_account(invitation, s, plex_user)
        and (invitation.unlimited or not _server_used(invitation, s, plex_user))
    ]
    if not servers:
        return None, "No servers left to provision"
    return (invitation, plex_user, servers), None


def _password_page(
    code: str,
    invitation: Invitation,
    plex_user: User,
    servers: list[MediaServer],
    error: str | None = None,
) -> str:
    """The password step: the Plex row is done, the other servers wait."""
    return render_template(
        "choose-password.html",
        code=code,
        invitation=invitation,
        plex_user=plex_user,
        servers=servers,
        error=error,
    )


def _create_remaining_accounts(
    code: str,
    invitation: Invitation,
    plex_user: User,
    servers: list[MediaServer],
    pw: str,
):
    """Create the LDAP user and the accounts on the non-Plex servers.

    The caller holds the claim on the invitation. Returns the response.
    """
    # The accounts use the name and email of this session's Plex user
    username = plex_user.username
    email = plex_user.email
    guest_email.joined_with_plex(plex_user)

    # Create LDAP user if configured
    from app.services.ldap.invitation_ldap import InvitationLDAPHandler

    ldap_handler = InvitationLDAPHandler(invitation)
    is_ldap_user = ldap_handler.should_create_ldap_user()

    # A retry after a failed server keeps the LDAP user of the first attempt.
    if is_ldap_user and not plex_join.flag("ldap_user_created"):
        # An existing directory account stays as it is. The name comes from
        # Plex, so the invitee cannot choose another one here.
        if ldap_handler.user_exists(username):
            structlog.get_logger().warning(
                "Invite password step: LDAP user exists already",
                code=code,
                username=username,
            )
            return _password_page(
                code,
                invitation,
                plex_user,
                servers,
                error=_(
                    "Your Plex username is already used by another account on "
                    "this server. Ask the server admin for help."
                ),
            )

        ldap_success, ldap_result = ldap_handler.create_ldap_user(
            username=username,
            email=email,
            password=pw,
        )

        if not ldap_success:
            # No media account without the LDAP user. The details can hold
            # DNs and directory errors: log them for the admin.
            structlog.get_logger().error(
                "Invite password step: LDAP user not created",
                code=code,
                username=username,
                error=ldap_result,
            )
            return _password_page(
                code,
                invitation,
                plex_user,
                servers,
                error=_(
                    "Your account could not be created. Contact the server "
                    "administrator."
                ),
            )
        plex_join.set_flag("ldap_user_created", True)

    # Provision accounts on remaining servers
    from app.services.expiry import calculate_user_expiry
    from app.services.invites import mark_server_used
    from app.services.media.client_base import CLIENTS, store_joined_user
    from app.services.media.cwng import CwngError
    from app.services.media.navidrome import NavidromeUsernameTaken
    from app.services.media.service import get_client_for_media_server

    # Calculate expiry will be done per-server to allow server-specific expiry

    failed = []
    refused = []
    name_taken = False
    created = 0
    for srv in servers:
        if srv.server_type not in (
            "jellyfin",
            "emby",
            "audiobookshelf",
            "kavita",
            "romm",
            "navidrome",
            "cwng",
        ):
            continue  # unknown server type

        # Check again just before the account is created: on an unlimited
        # invite, another request of this Plex user can have made it.
        if _has_account(invitation, srv, plex_user):
            continue

        # The id of a Navidrome or CWNG account that has no stored row yet.
        new_account_id = None
        client = None
        try:
            client = get_client_for_media_server(srv)
            permissions = _media_permission_flags(invitation, srv)
            if srv.server_type in ("jellyfin", "emby"):
                uid = client.create_user(username, pw)
                permissions = _apply_safe_media_user_policy(
                    client, uid, invitation, srv
                )
            elif srv.server_type == "audiobookshelf":
                allow_downloads = permissions["allow_downloads"]
                uid = client.create_user(
                    username, pw, email=email, allow_downloads=allow_downloads
                )
                client.apply_invite_libraries(uid, invitation, allow_downloads)
            elif srv.server_type == "kavita":
                # Same library selection and Download role as a Kavita-only
                # invite (KavitaClient._do_join): unset means downloads allowed
                library_ids = [
                    lib.external_id
                    for lib in (invitation.libraries or [])
                    if lib.server_id == srv.id
                ]
                allow_downloads = getattr(invitation, "allow_downloads", True)
                if allow_downloads is None:
                    allow_downloads = True
                permissions["allow_downloads"] = allow_downloads
                uid = client.create_user(
                    username,
                    pw,
                    email=email or "",
                    library_ids=library_ids,
                    allow_downloads=allow_downloads,
                )
            elif srv.server_type == "cwng":
                # Same rule as a CWNG-only invite (CwngClient._do_join): the
                # invitation decides, not the default of the server.
                allow_downloads = client._invite_allow_downloads(invitation)
                permissions["allow_downloads"] = allow_downloads
                uid = client.create_user(
                    username,
                    pw,
                    email=email or "",
                    allow_downloads=allow_downloads,
                )
                new_account_id = uid
            elif srv.server_type == "navidrome":
                # The libraries of the invitation, as a Navidrome-only invite
                # (NavidromeClient._do_join). Navidrome has no download
                # setting for each user, so the invite flag has no effect.
                uid = client.create_invited_user(username, pw, email or "", invitation)
                new_account_id = uid
                permissions["allow_downloads"] = True
            else:
                uid = client.create_user(username, pw, email=email)

            # Calculate server-specific expiry for this user
            user_expires = calculate_user_expiry(invitation, srv.id)

            # store local DB row with proper expiry
            new_user = store_joined_user(
                {
                    "username": username,
                    "email": email,
                    "token": uid,
                    "code": code,
                    "server_id": srv.id,
                    # The expiry of the invitation, for this server
                    "expires": user_expires,
                    "is_ldap_user": is_ldap_user,
                    "is_admin": False,
                    "allow_downloads": permissions["allow_downloads"],
                    "allow_live_tv": permissions["allow_live_tv"],
                    "allow_camera_upload": permissions["allow_mobile_uploads"],
                },
                CLIENTS[srv.server_type]._user_key,
            )
            db.session.commit()
            new_account_id = None

            invitation.used_by = invitation.used_by or new_user
            mark_server_used(invitation, srv.id, new_user)
            created += 1
            if is_ldap_user:
                # As in the join form. The account works without it.
                try:
                    client.use_ldap_login(uid, username, pw)
                except Exception:
                    structlog.get_logger().exception(
                        "Invite password step: LDAP login not set",
                        server=srv.name,
                    )
        except Exception as exc:
            db.session.rollback()
            failed.append(srv.name)
            import logging

            if isinstance(exc, NavidromeUsernameTaken):
                # The existing account stays as it is. The name comes from
                # Plex, so the invitee cannot choose another one here.
                name_taken = True
            elif isinstance(exc, CwngError):
                # CWNG tells the invitee why, for example its password rules.
                refused.append(f"{srv.name}: {exc}")
            logging.error("Failed to provision user on %s: %s", srv.name, exc)
            if new_account_id and client is not None:
                # No row in Wizarr means no expiry, and a retry would find
                # the username taken: do not keep the account.
                client.delete_new_account(new_account_id, username)

    if failed:
        # No media account was made: remove the directory user that this
        # attempt made, so that a retry makes it again with the new password.
        if not created and ldap_handler.remove_created_user():
            plex_join.set_flag("ldap_user_created", False)
        # Keep the Plex step, so that the invitee can try again.
        if name_taken:
            error = _(
                "Your Plex username is already used by another account on "
                "this server. Ask the server admin for help."
            )
        else:
            error = _(
                "Wizarr could not create your account on %(servers)s. Try again.",
                servers=", ".join(failed),
            )
            error = " ".join([error, *refused])
        return _password_page(code, invitation, plex_user, servers, error=error)

    # The Plex step allows one password step only
    plex_join.forget()
    session["wizard_access"] = code
    return redirect(url_for("wizard.start"))


@public_bp.route("/j/<code>/password", methods=["GET", "POST"])
@limiter.limit("20 per minute")
def password_prompt(code):
    step, reason = _password_step(code)
    if step is None:
        structlog.get_logger().warning(
            "Invite password step refused",
            code=code,
            reason=reason,
            ip=request.remote_addr,
        )
        return render_template("invalid-invite.html"), 404
    invitation, plex_user, servers = step

    if request.method == "POST":
        pw = request.form.get("password") or ""
        confirm = request.form.get("confirm") or ""
        if pw != confirm or len(pw) < 8:
            return _password_page(
                code,
                invitation,
                plex_user,
                servers,
                error="Passwords do not match or too short (8 chars).",
            )

        needs_special = password_rules.special_needed(servers)
        # Fallback: generate strong password if checkbox ticked or blank
        if request.form.get("generate") or pw.strip() == "":
            pw = password_rules.generate_password(special=needs_special)
        elif needs_special and not password_rules.is_complete(pw):
            return _password_page(
                code,
                invitation,
                plex_user,
                servers,
                error=password_rules.special_message(),
            )

        # Only one redemption of a limited invitation may make accounts.
        invited = cast(Any, invitation.servers)
        server_ids = [s.id for s in invited if s.server_type != "plex"]
        guest = Guest.of(plex_user.username, plex_user.email)
        claim = claim_invitation(invitation, server_ids, guest, proven=True)
        if claim is None:
            return (
                render_template(
                    "invalid-invite.html",
                    error=_(
                        "This invitation is being used right now. Try again later."
                    ),
                ),
                409,
            )
        try:
            return _create_remaining_accounts(code, invitation, plex_user, servers, pw)
        finally:
            release_invitation(invitation, server_ids, claim)

    # GET request – show form
    return _password_page(code, invitation, plex_user, servers)


# Proxied images are posters and artwork, which seldom change. A long browser
# cache saves the same download on each page load.
IMAGE_PROXY_MAX_AGE = 24 * 3600  # 1 day


def _image_proxy_response(data: bytes, content_type: str) -> Response:
    """Build a browser-safe, cacheable response for proxied image bytes."""
    response = Response(data, content_type=content_type)
    response.headers["Cache-Control"] = f"public, max-age={IMAGE_PROXY_MAX_AGE}"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


# ─── Image proxy to allow internal artwork URLs ─────────────────────────────
@public_bp.route("/image-proxy")
def image_proxy():
    """
    Secure image proxy using opaque tokens instead of URLs.

    This prevents SSRF attacks by not exposing the underlying URL.
    Only accepts signed tokens generated by ImageProxyService.
    """
    from app.services.image_proxy import ImageProxyService

    token = request.args.get("token")
    if not token:
        return Response(status=400)

    try:
        # Validate token and resolve the upstream URL. Any misconfiguration (an
        # unset SECRET_KEY makes _get_secret fail closed) surfaces here as a 502
        # rather than an uncaught 500.
        mapping = ImageProxyService.validate_token(token)
        if not mapping:
            return Response(status=403)  # Invalid or expired token

        url = mapping["url"]
        server_id = mapping.get("server_id")

        # The cache key is the upstream image, not the token, so the entry
        # stays valid when the hourly token changes. Cache hits still require
        # a currently valid token: validate_token ran above. In particular,
        # this keeps cached image bytes from bypassing token expiry or
        # SECRET_KEY removal/rotation.
        cache_key = ImageProxyService.image_cache_key(server_id, url)
        cached_image = ImageProxyService.get_cached_image(cache_key)
        if cached_image:
            return _image_proxy_response(
                cached_image["data"], cached_image["content_type"]
            )

        # Prepare headers for authenticated requests (cached per server)
        headers = ImageProxyService.get_server_headers(server_id, url).copy()
        # Navidrome takes its credential in the query, signed again per fetch
        params = ImageProxyService.get_server_params(server_id, url)

        # Fetch the image using a pooled session to reuse TCP/TLS handshakes.
        # Artwork endpoints return the image directly, so redirects are not
        # followed: that keeps the authenticated header from being replayed to
        # another host if an upstream ever returns a 3xx.
        session = ImageProxyService.get_session(url, server_id)
        max_bytes = ImageProxyService.IMAGE_PROXY_MAX_BYTES
        with session.get(
            url,
            headers=headers,
            params=params,
            timeout=(5, 15),
            allow_redirects=False,
            stream=True,
        ) as r:
            r.raise_for_status()

            # Redirects are intentionally not followed; treat an unfollowed 3xx
            # as an upstream failure rather than serving its body. Log it so blank
            # artwork from a redirect-fronted upstream is diagnosable.
            if r.status_code >= 300:
                structlog.get_logger().warning(
                    "image-proxy upstream returned a redirect; not following",
                    status=r.status_code,
                )
                return Response(status=502)

            # Reject early on an honest Content-Length, then enforce a hard byte
            # cap while streaming so a large or malicious upstream cannot exhaust
            # memory on this unauthenticated route.
            declared_length = r.headers.get("Content-Length")
            if declared_length is not None:
                try:
                    if int(declared_length) > max_bytes:
                        return Response(status=502)
                except ValueError:
                    pass  # Unparseable header; the streaming cap below still applies.

            chunks: list[bytes] = []
            total = 0
            for chunk in r.iter_content(64 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    return Response(status=502)
                chunks.append(chunk)

            image_data = b"".join(chunks)
            content_type = r.headers.get("Content-Type", "image/jpeg")

        # Cache the image
        ImageProxyService.cache_image(cache_key, image_data, content_type)

        return _image_proxy_response(image_data, content_type)

    except Exception:
        return Response(status=502)


# ─── Password Reset ──────────────────────────────────────────────────────────
@public_bp.route("/reset/<code>", methods=["GET", "POST"])
@limiter.limit("10 per minute;50 per hour")
def reset_password(code):
    """Handle password reset via token link."""
    from app.services.password_reset import get_reset_token, use_reset_token

    # Validate the reset token
    token, error = get_reset_token(code)

    if not token:
        return render_template("password-reset-error.html", error=error, code=code)

    needs_special = password_rules.special_needed([token.user.server])

    def _reset_form(error=None):
        return render_template(
            "password-reset-form.html",
            code=code,
            username=token.user.username,
            expires_at=token.expires_at,
            password_rule=password_rules.special_message() if needs_special else None,
            error=error,
        )

    # GET request - show the password reset form
    if request.method == "GET":
        return _reset_form()

    # POST request - process the password reset
    new_password = request.form.get("new_password", "").strip()
    confirm_password = request.form.get("confirm_password", "").strip()

    # Validate passwords match
    if new_password != confirm_password:
        return _reset_form("Passwords do not match")

    # Validate password length
    if not (8 <= len(new_password) <= 128):
        return _reset_form("Password must be between 8 and 128 characters")

    # Use the reset token to change the password
    success, message = use_reset_token(code, new_password)

    if success:
        return render_template(
            "password-reset-success.html", username=token.user.username
        )
    return _reset_form(message)

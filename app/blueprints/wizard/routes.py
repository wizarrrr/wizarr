from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import frontmatter
import markdown
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_babel import _
from flask_login import current_user
from sqlalchemy.orm import joinedload

from app.extensions import db, login_manager
from app.jinja_filters import localized_date
from app.models import (
    Invitation,
    MediaServer,
    Settings,
    WizardBundle,
    WizardBundleStep,
    WizardStep,
)
from app.services import cwng_unseen, left_out_accounts, server_address
from app.services.invitation_flow import InvitationFlowManager
from app.services.invitation_flow.summary import InviteSummary
from app.services.invite_code_manager import InviteCodeManager
from app.services.link_preview import step_preview_name
from app.services.ombi_client import run_all_importers
from app.services.server_address import external_url_for_visitor
from app.services.wizard_access import (
    bundle_steps,
    get_bundle,
    public_bundle_steps,
    public_wizard_bundles,
    public_wizard_guides,
    wizard_acl_enabled,
)
from app.utils.urls import http_url

wizard_bp = Blueprint("wizard", __name__, url_prefix="/wizard")
BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent / "wizard_steps"


# Only allow access right after signup or when logged in
@wizard_bp.before_request
def restrict_wizard():
    """Restrict wizard access to authenticated users or invited sessions.

    Also validates invite codes on each request to prevent session expiration issues.
    Requirement 13.2: Session expiration checks with user-friendly error messages.
    """
    # The help page has no protected content, so everyone can open it.
    if request.endpoint == "wizard.no_access":
        return None

    # Skip further checks if the ACL feature is disabled
    if not wizard_acl_enabled():
        return None  # Allow everyone

    # Enforce ACL: allow only authenticated users or invited sessions
    if current_user.is_authenticated:
        return None

    if request.endpoint and "pre_wizard" in request.endpoint:
        invite_code = InviteCodeManager.get_invite_code()
        if invite_code:
            is_valid, _invitation = InviteCodeManager.validate_invite_code(invite_code)
            if not is_valid:
                flash(
                    _(
                        "Your invitation has expired or is no longer valid. "
                        "Please request a new invitation."
                    ),
                    "error",
                )
                InviteCodeManager.clear_invite_data()
                return redirect(url_for("public.root"))

    # Set by the server after a successful signup.
    if session.get("wizard_access"):
        return None

    # The invitation page (/j/<code>) stores the code in the session. Only a
    # code that is still valid gives access; request headers such as Referer
    # do not.
    invite_code = InviteCodeManager.get_invite_code()
    if invite_code:
        is_valid, _invitation = InviteCodeManager.validate_invite_code(invite_code)
        if is_valid:
            return None
        InviteCodeManager.clear_invite_data()

    # Show the help page, not the admin login (#997).
    return redirect(url_for("wizard.no_access"))


# ─── helpers ────────────────────────────────────────────────────
def _session_invitation(phase: str | None = None) -> Invitation | None:
    """The invitation of this visitor, or None.

    After the join, ``wizard_access`` has its code. Before the join,
    InviteCodeManager has the code of the link that the visitor opened; that
    link must still be valid. A guest of one invitation can open the link of
    a second one, so the steps before the join (phase "pre") use the open
    link first.
    """

    def joined() -> Invitation | None:
        code = session.get("wizard_access")
        if not code:
            return None
        return Invitation.query.filter(
            db.func.lower(Invitation.code) == code.lower()
        ).first()

    def opened() -> Invitation | None:
        code = InviteCodeManager.get_invite_code()
        return InviteCodeManager.validate_invite_code(code)[1]

    if phase == "pre":
        return opened() or joined()
    return joined() or opened()


def _get_server_context(
    server_type: str, phase: str | None = None
) -> dict[str, str | int | None]:
    """The variables of a step: its server and the invitation of the visitor.

    The server is the first of these: the server of this type of the
    invitation, any server of this type, any server of the invitation (a
    "custom" step has no server type), any server.
    """
    invitation = _session_invitation(phase)
    invited: list[MediaServer] = []
    if invitation:
        invited = list(invitation.servers) or (
            [invitation.server] if invitation.server else []
        )
    server = (
        next((s for s in invited if s.server_type == server_type), None)
        or MediaServer.query.filter_by(server_type=server_type).first()
        or next(iter(invited), None)
        or MediaServer.query.first()
    )

    context: dict[str, str | int | None] = _invitation_context(invitation, invited)
    if server:
        # Server-specific variables that steps can use
        # Both names give the address for the users: the external URL when
        # the server has one. The internal URL is for Wizarr only. _settings
        # gives the same value for settings.server_url.
        context["external_url"] = external_url_for_visitor(server) or server.url or ""
        context["server_url"] = context["external_url"]
        context["server_name"] = getattr(server, "name", "") or ""
        context["server_type"] = server.server_type
    else:
        # Fallback values to prevent template errors
        context["external_url"] = ""
        context["server_url"] = ""
        context["server_name"] = ""
        context["server_type"] = server_type

    return context


def _invitation_context(
    invitation: Invitation | None, servers: list[MediaServer]
) -> dict[str, str | int | None]:
    """The variables of the invitation. A variable without a value is empty.

    The label is not here: only admins can see it.
    """
    summary = InviteSummary(invitation, servers) if invitation else None
    return {
        "guest_name": (invitation.guest_name if invitation else None) or "",
        "guest_message": (invitation.guest_message if invitation else None) or "",
        "invite_expires": (
            localized_date(summary.expires) if summary and summary.expires else ""
        ),
        "access_days": (summary.duration_days if summary else None) or "",
    }


def _step_server_name(server_type: str | None, phase: str | None = None) -> str:
    """The name of the server of this type, for the line above the step."""
    if not server_type:
        return ""
    context = _get_server_context(server_type, phase)
    if context["server_type"] != server_type:
        return ""
    return str(context["server_name"])


def _preview_name(server_type: str | None, phase: str) -> str | None:
    """The name for the link preview of a step before the join, else None."""
    invitation = _session_invitation(phase) if phase == "pre" else None
    if invitation is None:
        return None
    servers = InvitationFlowManager()._get_invitation_servers(invitation)
    return step_preview_name(servers, _step_server_name(server_type, phase))


def _settings() -> dict[str, str | None]:
    # Load all Settings rows **except** legacy server-specific keys. Those have
    # been migrated to the dedicated ``MediaServer`` table and should no longer
    # be sourced from the generic key/value store.
    LEGACY_KEYS: set[str] = {
        "server_type",
        "server_url",
        "external_url",
        "api_key",
        "server_name",
    }

    # Only Wizarr reads these lists of accounts and addresses. An imported step
    # can show each value that it gets.
    PRIVATE_KEYS = {
        cwng_unseen.SETTING_KEY,
        left_out_accounts.SETTING_KEY,
        server_address.SETTING_KEY,
    }

    data: dict[str, str | None] = {
        s.key: s.value
        for s in Settings.query.all()
        if s.key not in LEGACY_KEYS | PRIVATE_KEYS and not s.key.startswith("smtp_")
    }

    # ------------------------------------------------------------------
    # Determine the *active* server context in the following order of
    # precedence:
    #   1️⃣  Explicit invitation (wizard_access session key)
    #   2️⃣  First configured MediaServer row (arbitrary default)
    # If neither exists, the Wizard still needs sensible fallbacks so the
    # markdown templates render without errors.
    # ------------------------------------------------------------------

    srv = None

    # 1️⃣  Invitation override
    inv_code = session.get("wizard_access")
    if inv_code:
        inv = Invitation.query.filter_by(code=inv_code).first()
        if inv and inv.server:
            srv = inv.server

    # 2️⃣  Fallback to the first MediaServer row (if any)
    if srv is None:
        srv = MediaServer.query.first()

    # Populate the derived server fields so that existing Jinja templates that
    # reference ``settings.server_*`` continue to work seamlessly.
    if srv is not None:
        data["server_type"] = srv.server_type
        external_url = external_url_for_visitor(srv)
        data["server_url"] = external_url or srv.url
        if external_url:
            data["external_url"] = external_url
        if getattr(srv, "name", None):
            data["server_name"] = srv.name

    # If still missing, supply sane defaults to avoid KeyErrors in templates.
    data.setdefault("server_type", "plex")
    data.setdefault("server_url", "")

    return data


# Removed _eligible function as part of requires system overhaul


def _steps(server: str, _cfg: dict, category: str = "post_invite"):
    """Return ordered wizard steps for *server* and *category* filtered by eligibility.

    Args:
        server: Server type (plex, jellyfin, etc.)
        cfg: Configuration dictionary
        category: Step category ('pre_invite' or 'post_invite'),
            defaults to 'post_invite'

    Preference order:
        1. Rows from the new *wizard_step* table (if any exist for the given
           server_type and category).
        2. Legacy markdown files shipped in the repository (fallback, post_invite only).

    Returns:
        List of wizard steps (frontmatter.Post or _RowAdapter objects)
    """

    # ─── 1) DB-backed steps ────────────────────────────────────────────────
    try:
        db_rows = (
            WizardStep.query.filter_by(server_type=server, category=category)
            .order_by(WizardStep.position)
            .all()
        )
    except Exception as e:
        # Log database query errors for debugging (Requirement 13.3, 13.5)
        current_app.logger.error(
            f"Database error querying wizard steps for {server}/{category}: {e}",
            exc_info=True,
        )
        db_rows = []  # Fallback to empty list or legacy files

    if db_rows:

        class _RowAdapter:
            """Lightweight shim exposing the subset of frontmatter.Post API
            used by helper functions: `.content` property and `.get()`.
            """

            __slots__ = ("_require", "content")

            def __init__(self, row: "WizardStep"):
                self.content = row.markdown
                # Mirror frontmatter key `require` from DB boolean
                self._require = bool(getattr(row, "require_interaction", False))

            def get(self, key, default=None):
                if key == "require":
                    return self._require
                return default

            def __iter__(self):
                """Make _RowAdapter iterable for compatibility."""
                return iter([self])

        steps = [_RowAdapter(r) for r in db_rows]
        if steps:
            return steps

    # ─── 2) Fallback to bundled markdown files ─────────────────────────────
    # Legacy markdown files are always treated as post_invite only
    if category == "post_invite":
        files = sorted((BASE_DIR / server).glob("*.md"))
        return [frontmatter.load(str(f)) for f in files]

    # No pre_invite steps in legacy files
    return []


def _gather_steps_with_phases(
    server: str,
    cfg: dict,
    *,
    include_pre: bool = False,
    include_post: bool = True,
) -> tuple[list, list[str]]:
    """Collect wizard steps along with their category for downstream rendering."""

    ordered_steps: list = []
    phases: list[str] = []

    if include_pre:
        pre_steps = _steps(server, cfg, category="pre_invite")
        ordered_steps.extend(pre_steps)
        phases.extend(["pre"] * len(pre_steps))

    if include_post:
        post_steps = _steps(server, cfg, category="post_invite")
        ordered_steps.extend(post_steps)
        phases.extend(["post"] * len(post_steps))

    return ordered_steps, phases


def _render(post, ctx: dict, server_type: str | None = None) -> str:
    """Render a post (frontmatter.Post or _RowAdapter) with context.

    Handles rendering errors gracefully by logging and returning error message.
    Requirement 13.6: Graceful degradation for missing/broken steps.
    """
    from app.services.wizard_templates import (
        render_wizard_template,
        with_plain_guest_texts,
        wizard_context,
    )
    from app.services.wizard_widgets import (
        WIDGET_PATTERN,
        process_card_delimiters,
        process_widget_placeholders,
    )

    try:
        render_ctx = wizard_context(ctx)
        if server_type is not None:
            render_ctx["server_type"] = server_type

        # Keep widget calls out of Jinja. Insert their output after rendering.
        widget_calls = {}
        token_prefix = uuid4().hex

        def save_widget(match):
            token = f"WIZARR{token_prefix}WIDGET{len(widget_calls)}END"
            widget_calls[token] = match.group(0)
            return token

        source = WIDGET_PATTERN.sub(save_widget, post.content)
        rendered_content = render_wizard_template(
            source, with_plain_guest_texts(render_ctx)
        )
        for token, widget_source in widget_calls.items():
            widget_html = (
                process_widget_placeholders(
                    widget_source, server_type, context=render_ctx
                )
                if server_type and token in rendered_content
                else ""
            )
            rendered_content = rendered_content.replace(token, widget_html)

        return markdown.markdown(
            process_card_delimiters(rendered_content),
            extensions=["fenced_code", "tables", "attr_list"],
        )
    except Exception as e:
        current_app.logger.error(
            f"Error rendering wizard step for {server_type}: {e}", exc_info=True
        )
        # Return a user-friendly error message in HTML
        return f"""
        <div class="alert alert-error">
            <h3>{_("Error Loading Step")}</h3>
            <p>{
            _(
                "This step could not be loaded. Please contact the "
                "administrator or skip to the next step."
            )
        }</p>
        </div>
        """


def _serve_wizard(
    server: str,
    idx: int,
    steps: list,
    phase: str,
    *,
    completion_url: str | None = None,
    completion_label: str | None = None,
    current_step_phase: str | None = None,
):
    """Common wizard rendering logic for both pre and post-wizard.

    Args:
        server: Server type (plex, jellyfin, etc.)
        idx: Current step index
        steps: List of wizard steps (frontmatter.Post or _RowAdapter objects)
        phase: 'pre' or 'post' to indicate which phase

    Returns:
        Rendered template response with appropriate headers
    """
    if not steps:
        abort(404)

    cfg = _settings()
    # read the dir flag HTMX sends ('' | 'prev' | 'next')
    direction = request.values.get("dir", "")

    idx = max(0, min(idx, len(steps) - 1))
    post = steps[idx]

    # Merge server-specific context (external_url, server_url, etc.) into config
    server_ctx = _get_server_context(server, phase)
    html = _render(post, cfg | server_ctx | {"_": _}, server_type=server)

    # Determine if this step requires interaction
    # (front matter `require: true` or DB flag)
    require_interaction = False
    try:
        require_interaction = bool(
            getattr(post, "get", lambda _k, _d=None: None)("require", False)
        )
    except Exception:
        require_interaction = False

    # Determine which template to use based on request type
    if not request.headers.get("HX-Request"):
        # Initial page load - full wrapper with UI chrome
        page = "wizard/frame.html"
    else:
        # HTMX request - content-only partial
        page = "wizard/_content.html"

    # Determine which phase label should be displayed for the current step. Preview
    # flows pass in the actual category per step, while legacy routes rely on the
    # global ``phase`` flag.
    display_phase = None
    if current_step_phase in {"pre", "post"}:
        display_phase = current_step_phase
    elif phase in {"pre", "post"}:
        display_phase = phase

    response = render_template(
        page,
        body_html=html,
        idx=idx,
        max_idx=len(steps) - 1,
        server_type=server,
        current_server_type=server,
        step_server_name=_step_server_name(server, phase),
        preview_name=_preview_name(server, phase),
        direction=direction,
        require_interaction=require_interaction,
        phase=phase,  # NEW: Pass phase to template
        step_phase=display_phase,
        completion_url=completion_url,
        completion_label=completion_label,
    )

    # Add custom headers for client-side updates (HTMX requests only)
    if request.headers.get("HX-Request"):
        from flask import make_response

        resp = make_response(response)
        resp.headers["X-Wizard-Idx"] = str(idx)
        resp.headers["X-Require-Interaction"] = (
            "true" if require_interaction else "false"
        )
        resp.headers["X-Wizard-Step-Phase"] = display_phase or ""
        return resp

    return response


def _get_server_type_from_invitation(invitation: Invitation) -> str | None:
    """Get server type from invitation.

    Args:
        invitation: Invitation object

    Returns:
        Server type string (e.g., 'plex', 'jellyfin') or None if no servers configured

    Note:
        This function maintains server-agnostic architecture by never hardcoding
        a specific server type as a fallback. If no servers are configured,
        it returns None and the caller should handle this appropriately.
    """
    # Priority 1: Check new many-to-many relationship
    if hasattr(invitation, "servers") and invitation.servers:
        return invitation.servers[0].server_type  # type: ignore

    # Priority 2: Check legacy single server relationship (backward compatibility)
    if hasattr(invitation, "server") and invitation.server:
        return invitation.server.server_type

    # Priority 3: Fallback to first configured server in the system
    first_srv = MediaServer.query.first()
    if first_srv:
        return first_srv.server_type

    # No servers configured - return None to signal error condition
    return None


# ─── routes ─────────────────────────────────────────────────────
@wizard_bp.route("/pre-wizard")
@wizard_bp.route("/pre-wizard/<int:idx>")
def pre_wizard(idx: int = 0):
    """Display pre-invite wizard steps before user accepts invitation.

    This endpoint shows wizard steps that should be viewed before the user
    accepts an invitation and creates their account. It validates the invite
    code on each request and redirects appropriately if:
    - Invite code is invalid/expired
    - No pre-invite steps exist for the invitation's service
    - No media servers are configured

    For multi-server invitations, this redirects to the combo route with
    category=pre_invite to show steps from all servers in sequence.

    Args:
        idx: Current step index (default: 0)

    Returns:
        Rendered wizard template or redirect response
    """
    invite_code = InviteCodeManager.get_invite_code()
    if not invite_code:
        flash(_("Invalid or expired invitation"), "error")
        current_app.logger.warning("Pre-wizard accessed without invite code in session")
        return redirect(url_for("public.root"))

    is_valid, invitation = InviteCodeManager.validate_invite_code(invite_code)

    if not is_valid or not invitation:
        flash(_("Invalid or expired invitation"), "error")
        current_app.logger.warning(
            f"Pre-wizard accessed with invalid invite code: {invite_code}"
        )
        InviteCodeManager.clear_invite_data()
        return redirect(url_for("public.root"))

    # Bundle override: redirect to bundle wizard if invitation has a bundle
    if invitation.wizard_bundle_id:
        session["wizard_bundle_id"] = invitation.wizard_bundle_id
        return redirect(url_for("wizard.bundle_view", idx=idx))

    # Check if this is a multi-server invitation
    # Priority 1: Check new many-to-many relationship
    servers = []
    try:
        if hasattr(invitation, "servers") and invitation.servers:
            # Access the relationship - SQLAlchemy will load it
            servers = list(invitation.servers)  # type: ignore
    except Exception as e:
        current_app.logger.error(
            f"Error loading servers for invitation {invite_code}: {e}", exc_info=True
        )
        servers = []

    # Priority 2: Check legacy single server relationship
    if not servers and hasattr(invitation, "server") and invitation.server:
        try:
            servers = [invitation.server]
        except Exception as e:
            current_app.logger.error(
                f"Error loading legacy server for invitation {invite_code}: {e}",
                exc_info=True,
            )
            servers = []

    # Handle multi-server invitations (Requirements 10.1, 10.2, 10.3, 10.4)
    if len(servers) > 1:
        # Set up wizard_server_order for combo route
        server_order = [s.server_type for s in servers]
        session["wizard_server_order"] = server_order

        # Redirect to combo route with pre_invite category (path-based)
        return redirect(url_for("wizard.combo", category="pre_invite"))

    # Single server invitation - handle normally
    # Determine server type from invitation
    server_type = _get_server_type_from_invitation(invitation)

    # Handle case where no servers are configured
    if not server_type:
        flash(
            _(
                "No media servers are configured. Please contact the "
                "administrator to set up a media server."
            ),
            "error",
        )
        current_app.logger.error(f"No servers configured for invitation {invite_code}")
        return redirect(url_for("public.root"))

    # Get pre-invite steps with error handling
    try:
        cfg = _settings()
        steps = _steps(server_type, cfg, category="pre_invite")
    except Exception as e:
        current_app.logger.error(
            f"Error loading pre-wizard steps for {server_type}: {e}", exc_info=True
        )
        flash(
            _("Unable to load wizard steps. Proceeding to invitation acceptance."),
            "warning",
        )
        InviteCodeManager.mark_pre_wizard_complete()
        return redirect(url_for("public.invite", code=invite_code))

    if not steps:
        # No pre-invite steps, mark as complete and redirect to join
        InviteCodeManager.mark_pre_wizard_complete()
        return redirect(url_for("public.invite", code=invite_code))

    # Check if user is trying to advance beyond the final step
    direction = request.values.get("dir", "")
    if direction == "next" and (len(steps) == 1 or idx >= len(steps)):
        InviteCodeManager.mark_pre_wizard_complete()
        return redirect(url_for("public.invite", code=invite_code))

    # Render wizard using existing _serve_wizard logic
    return _serve_wizard(
        server_type,
        idx,
        steps,
        "pre",
        completion_url=url_for("wizard.pre_wizard_complete"),
        completion_label=_("Continue to Invite"),
    )


@wizard_bp.route("/pre-wizard/complete")
def pre_wizard_complete():
    """Mark pre-wizard as complete and redirect to the invite page."""

    invite_code = InviteCodeManager.get_invite_code()
    if not invite_code:
        flash(_("Invalid or expired invitation"), "error")
        current_app.logger.warning(
            "Pre-wizard completion attempted without invite code"
        )
        return redirect(url_for("public.root"))

    InviteCodeManager.mark_pre_wizard_complete()
    redirect_url = url_for("public.invite", code=invite_code)

    if request.headers.get("HX-Request"):
        # Return an empty HTMX response that instructs the client to
        # perform a full redirect.
        response = make_response("", 204)
        response.headers["HX-Redirect"] = redirect_url
        return response

    return redirect(redirect_url)


@wizard_bp.route("/post-wizard")
@wizard_bp.route("/post-wizard/<int:idx>")
def post_wizard(idx: int = 0):
    """Display post-invite wizard steps after user accepts invitation.

    This endpoint shows wizard steps that should be viewed after the user
    accepts an invitation and creates their account. It validates authentication
    and redirects appropriately if:
    - User is not authenticated and has no wizard_access session
    - No post-invite steps exist for the service
    - No media servers are configured

    For multi-server invitations, this redirects to the combo route with
    category=post_invite to show steps from all servers in sequence.

    Args:
        idx: Current step index (default: 0)

    Returns:
        Rendered wizard template or redirect response
    """
    # Check authentication (user must have accepted invitation)
    # Allow access if user is authenticated OR has wizard_access session
    if not current_user.is_authenticated and not session.get("wizard_access"):
        current_app.logger.warning("Post-wizard accessed without authentication")
        return redirect(url_for("wizard.no_access"))

    # Determine server type from invitation or first configured server
    server_type = None
    inv_code = session.get("wizard_access")
    invitation = None

    if inv_code:
        try:
            invitation = Invitation.query.filter_by(code=inv_code).first()
        except Exception as e:
            current_app.logger.error(
                f"Error querying invitation {inv_code}: {e}", exc_info=True
            )
            invitation = None

        if invitation:
            if invitation.wizard_bundle_id:
                session["wizard_bundle_id"] = invitation.wizard_bundle_id
                return redirect(url_for("wizard.bundle_view", idx=idx))

            # Check if this is a multi-server invitation
            servers = []
            try:
                if hasattr(invitation, "servers") and invitation.servers:
                    servers = list(invitation.servers)  # type: ignore
            except Exception as e:
                current_app.logger.error(
                    f"Error loading servers for invitation {inv_code}: {e}",
                    exc_info=True,
                )
                servers = []

            # Priority 2: Check legacy single server relationship
            if not servers and hasattr(invitation, "server") and invitation.server:
                try:
                    servers = [invitation.server]
                except Exception as e:
                    current_app.logger.error(
                        f"Error loading legacy server for invitation {inv_code}: {e}",
                        exc_info=True,
                    )
                    servers = []

            # Handle multi-server invitations (Requirements 10.1, 10.2, 10.3, 10.4)
            if len(servers) > 1:
                # Set up wizard_server_order for combo route
                server_order = [s.server_type for s in servers]
                session["wizard_server_order"] = server_order

                # Redirect to combo route with post_invite category (path-based)
                return redirect(url_for("wizard.combo", category="post_invite"))

            # Single server invitation
            server_type = _get_server_type_from_invitation(invitation)

    # Fallback to first configured server if no invitation context
    if not server_type:
        try:
            first_srv = MediaServer.query.first()
            if first_srv:
                server_type = first_srv.server_type
        except Exception as e:
            current_app.logger.error(
                f"Error querying media servers: {e}", exc_info=True
            )

        if not server_type:
            flash(
                _(
                    "No media servers are configured. Please contact the "
                    "administrator to set up a media server."
                ),
                "error",
            )
            current_app.logger.error("No media servers configured for post-wizard")
            return redirect(url_for("public.root"))

    # Type guard: At this point, server_type is guaranteed to be a non-empty string
    assert server_type is not None and server_type != ""

    # Check for database-backed post-invite steps specifically
    # We don't want to fall back to legacy markdown files for post-wizard
    try:
        db_steps = (
            WizardStep.query.filter_by(server_type=server_type, category="post_invite")
            .order_by(WizardStep.position)
            .all()
        )
    except Exception as e:
        current_app.logger.error(
            f"Error querying post-wizard steps for {server_type}: {e}", exc_info=True
        )
        db_steps = []

    if not db_steps:
        # No post-invite steps in database, redirect to completion page
        return redirect(url_for("wizard.complete"))

    # Get post-invite steps (will use db_steps or fall back to legacy files)
    try:
        cfg = _settings()
        steps = _steps(server_type, cfg, category="post_invite")
    except Exception as e:
        current_app.logger.error(
            f"Error loading post-wizard steps for {server_type}: {e}", exc_info=True
        )
        # Gracefully complete the wizard
        flash(
            _(
                "Unable to load wizard steps. Setup complete! "
                "Welcome to your media server."
            ),
            "success",
        )
        return redirect(url_for("wizard.complete"))

    # Check if user is trying to advance past the final step
    direction = request.values.get("dir", "")
    if direction == "next" and (len(steps) == 1 or idx >= len(steps)):
        # User completed all post-wizard steps
        return redirect(url_for("wizard.complete"))

    # Render wizard using existing _serve_wizard logic
    return _serve_wizard(server_type, idx, steps, "post")


def _done_servers(code: str | None) -> list[dict[str, str | None]]:
    """Give the name, the type and the URL to open of each invited server.

    Only an external URL is given as "url": the internal URL often does not
    work outside the home network, and the page must not show it. Only http
    and https URLs count. Look up the invitation without the validity check,
    because a used invitation is no longer valid.
    """
    if not code:
        return []
    invitation = Invitation.query.filter(
        db.func.lower(Invitation.code) == code.lower()
    ).first()
    if invitation is None:
        return []
    servers = invitation.servers or ([invitation.server] if invitation.server else [])
    return [
        {
            "name": server.name,
            "server_type": server.server_type,
            "url": http_url(external_url_for_visitor(server)),
        }
        for server in servers
    ]


@wizard_bp.route("/complete")
def complete():
    """Done page after the last wizard step.

    It shows a tile for each server of the invitation, with a link to the
    servers that have an external URL and to their apps. It also clears the
    invitation data from the session and sets a cookie with the media server
    URL for the login page.
    """
    # A wizard step can request this URL with htmx. Load the done page as a
    # full page; that request does the clean-up.
    if request.headers.get("HX-Request"):
        response = make_response("", 204)
        response.headers["HX-Redirect"] = url_for("wizard.complete")
        return response

    # Grab media server URL before clearing session data
    invite_code = InviteCodeManager.get_invite_code()
    media_server_url = None
    if invite_code:
        _valid, invitation = InviteCodeManager.validate_invite_code(invite_code)
        if invitation:
            # Prefer multi-server list, fall back to single server
            servers = invitation.servers or (
                [invitation.server] if invitation.server else []
            )
            if servers:
                srv = cast(Any, servers)[0]
                media_server_url = external_url_for_visitor(srv) or srv.url

    servers = _done_servers(invite_code or session.get("wizard_access"))

    # Clear all invitation-related session data
    InviteCodeManager.clear_invite_data()
    session.pop("wizard_access", None)
    session.pop("wizard_server_order", None)
    session.pop("wizard_bundle_id", None)

    resp = make_response(render_template("wizard/done.html", servers=servers))

    # Set a long-lived cookie so the login page can offer a media server link
    if media_server_url:
        resp.set_cookie(
            "wizarr_media_server_url",
            media_server_url,
            max_age=60 * 60 * 24 * 365,  # 1 year
            samesite="Lax",
        )

    return resp


@wizard_bp.route("/")
def start():
    """Entry point – redirect to appropriate wizard based on context.

    This endpoint provides backward compatibility with the old /wizard URL.
    It intelligently redirects users to the appropriate wizard phase:

    - Authenticated users → /post-wizard (they've already accepted an invitation)
    - Users with invite code → /pre-wizard (they're in the invitation flow)
    - Others → a help page. If the wizard is public, the page links to the
      wizard steps. It does not send users to the admin login (#997).
    """
    # Right after a signup, the legacy Ombi user importer adds the new account.
    if session.get("wizard_access"):
        run_all_importers()

    # Priority 1: Check if user is authenticated or has wizard_access session
    # These users should see post-wizard steps
    if current_user.is_authenticated or session.get("wizard_access"):
        if session.get("wizard_bundle_id"):
            return redirect(url_for("wizard.bundle_view", idx=0))
        return redirect(url_for("wizard.post_wizard"))

    # Priority 2: Check for invite code in session (from InviteCodeManager)
    # These users should see pre-wizard steps
    invite_code = InviteCodeManager.get_invite_code()
    if invite_code:
        # Validate the invite code before redirecting
        is_valid, invitation = InviteCodeManager.validate_invite_code(invite_code)
        if is_valid and invitation:
            return redirect(url_for("wizard.pre_wizard"))
        # Invalid invite code - clear it and fall through to the help page
        InviteCodeManager.clear_invite_data()

    # Priority 3: No context available - show the help page
    return redirect(url_for("wizard.no_access"))


@wizard_bp.route("/help")
def no_access():
    """Help page for visitors who cannot open the wizard steps (#997).

    It tells invited users to open the link from their invitation. If the
    wizard is public ("Protect Wizard Access" is off), it links to the wizard
    steps of each server type and to each bundle that is a public guide.
    This page never redirects.
    """
    return render_template(
        "wizard/no_access.html",
        guides=public_wizard_guides(),
        bundles=public_wizard_bundles(),
    )


@wizard_bp.route("/<server>/<int:idx>")
def step(server, idx):
    """Preview of all steps of a server type.

    With "Protect Wizard Access" on, only admins can open it: an invitee uses
    the wizard of the invitation (pre_wizard, post_wizard, combo,
    bundle_view). With it off, other visitors can open only the setup guides
    of the help page (public_wizard_guides): not the "custom" steps of the
    bundles, and not a server type without a server.
    """
    if not current_user.is_authenticated:
        if wizard_acl_enabled():
            return login_manager.unauthorized()
        if server not in {guide.server_type for guide in public_wizard_guides()}:
            abort(404)
    cfg = _settings()
    steps, phases = _gather_steps_with_phases(
        server,
        cfg,
        include_pre=True,
        include_post=True,
    )

    if not steps:
        abort(404)

    normalized_idx = max(0, min(idx, len(steps) - 1))
    current_phase = phases[normalized_idx] if phases else None

    return _serve_wizard(
        server,
        normalized_idx,
        steps,
        phase="preview",
        current_step_phase=current_phase,
    )


# ─── combined wizard for multi-server invites ─────────────────────────────


@wizard_bp.route("/combo/<category>")
@wizard_bp.route("/combo/<category>/<int:idx>")
def combo(category: str, idx: int = 0):
    """Combined wizard for multi-server invites with category support.

    This route handles multi-server invitations by concatenating wizard steps
    from all servers in the invitation. It supports both pre-invite and post-invite
    categories, determined by the category path parameter.

    Args:
        category: 'pre_invite' or 'post_invite'
        idx: Current step index (default: 0)

    Returns:
        Rendered wizard template or redirect response
    """
    # Validate category parameter
    if category not in ["pre_invite", "post_invite"]:
        current_app.logger.warning(
            f"Invalid category '{category}' for combo wizard, defaulting to post_invite"
        )
        category = "post_invite"

    try:
        cfg = _settings()
    except Exception as e:
        current_app.logger.error(
            f"Error loading settings for combo wizard: {e}", exc_info=True
        )
        flash(_("Unable to load wizard configuration. Please try again."), "error")
        return redirect(url_for("wizard.start"))

    order = session.get("wizard_server_order") or []
    if not order:
        # fallback to normal wizard
        current_app.logger.warning(
            "Combo wizard accessed without server order in session"
        )
        return redirect(url_for("wizard.start"))

    # Determine phase for template rendering
    phase = "pre" if category == "pre_invite" else "post"
    invite_code = InviteCodeManager.get_invite_code()
    completion_url = url_for("wizard.pre_wizard_complete") if phase == "pre" else None
    completion_label = _("Continue to Invite") if phase == "pre" else None

    # Concatenate steps preserving order AND track which server each step belongs to
    # Deduplicate server types: steps are defined per type, not per instance,
    # so 2 Plex servers should not produce 2× the default Plex steps.
    seen_types: set[str] = set()
    unique_order: list[str] = []
    for t in order:
        if t not in seen_types:
            seen_types.add(t)
            unique_order.append(t)

    steps: list = []
    step_server_mapping: list = []  # Track which server type each step belongs to

    for stype in unique_order:
        # Get steps for this server type with the specified category
        try:
            server_steps = _steps(stype, cfg, category=category)
            steps.extend(server_steps)
            step_server_mapping.extend([stype] * len(server_steps))
        except Exception as e:
            current_app.logger.error(
                f"Error loading steps for {stype}/{category} in combo wizard: {e}",
                exc_info=True,
            )

    if not steps:
        if category == "pre_invite":
            # No pre-invite steps for any server - mark complete and redirect to join
            InviteCodeManager.mark_pre_wizard_complete()
            if invite_code:
                return redirect(url_for("public.invite", code=invite_code))
            return redirect(url_for("wizard.start"))
        # No post-invite steps for any server - redirect to completion
        return redirect(url_for("wizard.complete"))

    idx = max(0, min(idx, len(steps) - 1))

    # Check if we're on the last step and moving forward
    direction = request.values.get("dir", "")
    if direction == "next" and (len(steps) == 1 or idx >= len(steps)):
        if category == "pre_invite":
            # Completed all pre-invite steps for all servers
            InviteCodeManager.mark_pre_wizard_complete()
            if invite_code:
                return redirect(url_for("public.invite", code=invite_code))
            return redirect(url_for("wizard.start"))
        # Completed all post-invite steps for all servers
        return redirect(url_for("wizard.complete"))

    current_server_type = (
        step_server_mapping[idx] if idx < len(step_server_mapping) else order[0]
    )

    post = steps[idx]
    # Merge server-specific context for the current step's server
    server_ctx = _get_server_context(current_server_type, phase)
    html = _render(post, cfg | server_ctx | {"_": _}, server_type=current_server_type)

    require_interaction = False
    try:
        require_interaction = bool(
            getattr(post, "get", lambda _k, _d=None: None)("require", False)
        )
    except Exception:
        require_interaction = False

    # Determine which template to use based on request type
    if not request.headers.get("HX-Request"):
        # Initial page load - full wrapper with UI chrome
        page = "wizard/frame.html"
    else:
        # HTMX request - content-only partial
        page = "wizard/_content.html"

    response = render_template(
        page,
        body_html=html,
        idx=idx,
        max_idx=len(steps) - 1,
        server_type="combo",
        direction=direction,
        require_interaction=require_interaction,
        phase=phase,  # Pass phase based on category
        step_phase=phase,  # Pass step_phase to enable phase badge display
        # Pass current server type for display
        current_server_type=current_server_type,
        step_server_name=_step_server_name(current_server_type, phase),
        preview_name=_preview_name(current_server_type, phase),
        completion_url=completion_url,
        completion_label=completion_label,
    )

    # Add custom headers for client-side updates (HTMX requests only)
    if request.headers.get("HX-Request"):
        from flask import make_response

        resp = make_response(response)
        resp.headers["X-Wizard-Idx"] = str(idx)
        resp.headers["X-Require-Interaction"] = (
            "true" if require_interaction else "false"
        )
        resp.headers["X-Wizard-Step-Phase"] = (
            phase  # FIX: Add phase header for badge updates
        )
        resp.headers["X-Current-Server-Type"] = (
            current_server_type  # NEW: Indicate current server
        )
        return resp

    return response


# ─── bundle-specific wizard route ──────────────────────────────


@wizard_bp.route("/bundle/<int:idx>")
def bundle_view(idx: int):
    """Bundle-specific wizard route.

    Note: This function has custom logic for loading steps from bundles,
    so it doesn't use _serve_wizard() directly. However, it maintains the same
    rendering logic and template structure.
    """
    bundle_id = session.get("wizard_bundle_id")
    if not bundle_id:
        current_app.logger.warning(
            "Bundle wizard accessed without bundle_id in session"
        )
        return redirect(url_for("wizard.start"))

    try:
        bundle = db.session.get(WizardBundle, bundle_id)
    except Exception as e:
        current_app.logger.error(
            f"Error loading wizard bundle {bundle_id}: {e}", exc_info=True
        )
        flash(_("Unable to load wizard bundle. Please try again."), "error")
        return redirect(url_for("wizard.start"))

    if not bundle:
        current_app.logger.warning(f"Wizard bundle {bundle_id} not found")
        abort(404)

    # Determine current phase based on session context
    wizard_access = session.get("wizard_access")
    invite_code = InviteCodeManager.get_invite_code()

    if wizard_access:
        phase_context = "post"
    elif invite_code:
        phase_context = "pre"
    else:
        phase_context = "post" if current_user.is_authenticated else "pre"
        if phase_context == "post":
            invite_code = None

    if phase_context == "pre":
        if not invite_code:
            flash(_("Invalid or expired invitation"), "error")
            current_app.logger.warning(
                "Bundle pre-wizard accessed without invite code in session"
            )
            return redirect(url_for("public.root"))

        is_valid, invitation = InviteCodeManager.validate_invite_code(invite_code)
        if not is_valid or not invitation:
            flash(_("Invalid or expired invitation"), "error")
            current_app.logger.warning(
                f"Bundle pre-wizard accessed with invalid invite code: {invite_code}"
            )
            InviteCodeManager.clear_invite_data()
            return redirect(url_for("public.root"))
    else:
        invite_code = None

    # ordered steps via association table
    try:
        ordered = (
            WizardBundleStep.query.filter_by(bundle_id=bundle_id)
            .options(joinedload(WizardBundleStep.step))  # type: ignore
            .order_by(WizardBundleStep.position)
            .all()
        )
    except Exception as e:
        current_app.logger.error(
            f"Error loading steps for bundle {bundle_id}: {e}", exc_info=True
        )
        flash(_("Unable to load wizard steps. Please try again."), "error")
        return redirect(url_for("wizard.start"))

    if phase_context == "pre":
        steps_raw = [
            assoc.step
            for assoc in ordered
            if assoc.step and assoc.step.category == "pre_invite"
        ]
    else:
        steps_raw = [
            assoc.step
            for assoc in ordered
            if assoc.step and assoc.step.category == "post_invite"
        ]

    if not steps_raw:
        if phase_context == "pre":
            InviteCodeManager.mark_pre_wizard_complete()
            if invite_code:
                return redirect(url_for("public.invite", code=invite_code))
            return redirect(url_for("wizard.start"))
        return redirect(url_for("wizard.complete"))

    # adapt to frontmatter-like interface
    class _RowAdapter:
        __slots__ = ("_require", "content")

        def __init__(self, row: WizardStep):
            self.content = row.markdown
            self._require = bool(getattr(row, "require_interaction", False))

        def get(self, key, default=None):
            if key == "require":
                return self._require
            return default

    steps = [_RowAdapter(s) for s in steps_raw]
    idx = max(0, min(idx, len(steps) - 1))

    # Get the server type and category for the current step from the WizardStep
    current_server_type = steps_raw[idx].server_type if idx < len(steps_raw) else None
    current_category = (
        steps_raw[idx].category if idx < len(steps_raw) else "post_invite"
    )

    # Determine phase based on current step's category
    # Bundles can contain mixed pre/post-invite steps, so we use
    # the current step's category
    phase = "pre" if current_category == "pre_invite" else "post"

    post = steps[idx]

    # Render with error handling
    try:
        settings = _settings()
        html = _render(
            post,
            settings
            | {"_": _}
            | _get_server_context(current_server_type or "", phase_context),
            server_type=current_server_type,
        )
    except Exception as e:
        current_app.logger.error(
            f"Error rendering bundle step {idx} for bundle {bundle_id}: {e}",
            exc_info=True,
        )
        # Return error message HTML
        # (already handled by _render, but catch any other errors)
        html = f"""
        <div class="alert alert-error">
            <h3>{_("Error Loading Step")}</h3>
            <p>{
            _(
                "This step could not be loaded. Please contact the "
                "administrator or skip to the next step."
            )
        }</p>
        </div>
        """

    require_interaction = False
    try:
        require_interaction = bool(
            getattr(post, "get", lambda _k, _d=None: None)("require", False)
        )
    except Exception:
        require_interaction = False

    completion_url = None
    completion_label = None
    if phase_context == "pre":
        completion_url = url_for("wizard.pre_wizard_complete")
        completion_label = _("Continue to Invite")

    # Determine which template to use based on request type
    if not request.headers.get("HX-Request"):
        # Initial page load - full wrapper with UI chrome
        page = "wizard/frame.html"
    else:
        # HTMX request - content-only partial
        page = "wizard/_content.html"

    response = render_template(
        page,
        body_html=html,
        idx=idx,
        max_idx=len(steps) - 1,
        server_type="bundle",
        current_server_type=current_server_type,
        step_server_name=_step_server_name(current_server_type, phase_context),
        preview_name=_preview_name(current_server_type, phase_context),
        direction=request.values.get("dir", ""),
        require_interaction=require_interaction,
        phase=phase,  # Phase determined by current step's category
        step_phase=phase,
        completion_url=completion_url,
        completion_label=completion_label,
    )

    # Add custom headers for client-side updates (HTMX requests only)
    if request.headers.get("HX-Request"):
        from flask import make_response

        resp = make_response(response)
        resp.headers["X-Wizard-Idx"] = str(idx)
        resp.headers["X-Require-Interaction"] = (
            "true" if require_interaction else "false"
        )
        resp.headers["X-Wizard-Step-Phase"] = phase
        return resp

    return response


# ─── bundle as a public guide, bundle preview (admin) ──────────


class _StepRow:
    """A WizardStep with the interface of frontmatter.Post that _render uses."""

    __slots__ = ("_require", "content")

    def __init__(self, row: WizardStep):
        self.content = row.markdown
        self._require = bool(getattr(row, "require_interaction", False))

    def get(self, key, default=None):
        if key == "require":
            return self._require
        return default


def _serve_bundle_step(
    bundle_id: int,
    idx: int,
    steps: list[WizardStep],
    phases: list[str],
    *,
    public: bool,
):
    """Render one step of a bundle for bundle_preview or public_bundle.

    ``public`` is for the public guide: the Previous / Next links stay on
    /wizard/guide and the step has no labels of the admin preview.
    """
    idx = max(0, min(idx, len(steps) - 1))
    step = steps[idx]
    post = _StepRow(step)
    current_server_type = step.server_type

    context = _settings() | {"_": _} | _get_server_context(current_server_type or "")
    html = _render(post, context, server_type=current_server_type)

    require_interaction = bool(post.get("require", False))
    is_htmx = bool(request.headers.get("HX-Request"))
    response = render_template(
        "wizard/_content.html" if is_htmx else "wizard/frame.html",
        body_html=html,
        idx=idx,
        max_idx=len(steps) - 1,
        server_type="bundle",
        current_server_type=current_server_type,
        step_server_name=_step_server_name(current_server_type),
        bundle_id=bundle_id,
        # The endpoint of the Previous / Next links (wizard/steps.html).
        bundle_step_endpoint=(
            "wizard.public_bundle" if public else "wizard.bundle_preview"
        ),
        direction=request.values.get("dir", ""),
        require_interaction=require_interaction,
        phase="guide" if public else "preview",
        step_phase=phases[idx],
        completion_url=None,
        completion_label=None,
        is_bundle_preview=not public,
    )
    if not is_htmx:
        return response

    # The state for js/pages/wizard.js.
    resp = make_response(response)
    resp.headers["X-Wizard-Idx"] = str(idx)
    resp.headers["X-Require-Interaction"] = "true" if require_interaction else "false"
    resp.headers["X-Wizard-Step-Phase"] = phases[idx]
    return resp


@wizard_bp.route("/guide/<int:bundle_id>/<int:idx>")
def public_bundle(bundle_id: int, idx: int):
    """A bundle as a setup guide for everyone (#1579).

    It opens only for a bundle with "Public guide" on, and for a visitor
    only when "Protect Wizard Access" is off: the rule of the guides of the
    server types in step(). A private bundle, a bundle without steps and an
    ID that does not exist give the same answer, also to an admin: 404, or
    the sign-in when the wizard is protected.
    """
    is_admin = current_user.is_authenticated
    if not is_admin and wizard_acl_enabled():
        return login_manager.unauthorized()
    guide = public_bundle_steps(bundle_id, for_admin=is_admin)
    if guide is None:
        abort(404)
    steps, phases = guide
    return _serve_bundle_step(bundle_id, idx, steps, phases, public=True)


@wizard_bp.route("/bundle-preview/<int:bundle_id>/<int:idx>")
def bundle_preview(bundle_id: int, idx: int):
    """Admin preview for custom bundles.

    Only admins can open it: an invitee sees the bundle of the invitation
    through bundle_view. Until v2026.12.1 everyone could open this address,
    and admins shared it. So a visitor goes to the public guide, but only
    for a bundle that is a public guide now. For all other bundles and IDs
    the visitor gets the sign-in, as before.

    Displays all bundle steps (both pre_invite and post_invite) in sequence,
    similar to how the regular wizard preview works for server-specific steps.
    """
    if not current_user.is_authenticated:
        if public_bundle_steps(bundle_id) is not None:
            return redirect(
                url_for("wizard.public_bundle", bundle_id=bundle_id, idx=idx)
            )
        return login_manager.unauthorized()

    if get_bundle(bundle_id) is None:
        current_app.logger.warning(f"Bundle {bundle_id} not found for preview")
        abort(404)

    steps, phases = bundle_steps(bundle_id)
    if not steps:
        flash(_("This bundle has no steps to preview."), "info")
        # The bundle list shows the notice (settings/wizard/_sub_nav.html).
        return redirect(url_for("wizard_admin.list_bundles"))

    return _serve_bundle_step(bundle_id, idx, steps, phases, public=False)

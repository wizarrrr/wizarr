# app/blueprints/setup/routes.py
"""The first-run setup wizard (/setup/).

1. Admin account (/setup/), then an optional passkey (/setup/passkey)
2. Connect your media server (/setup/server)
3. Libraries (/setup/libraries)
4. First invite (/setup/invite)
5. Done (/setup/done)

Between steps 4 and 5, one page shows an idea, Wizarr Cloud (/setup/cloud,
app/services/wizarr_cloud.py). It is not a step: the progress stays at step
4, nothing is saved, and /setup/ never resumes there. The invitation step
opens it; "Do this later" at step 2 goes to Done without it.

Step 1 is open only while no admin account exists. The other steps are for a
signed-in admin. The admin can do steps 2 to 4 later ("Do this later").

The progress comes from the data: a media server exists, an invitation
exists. The setting ``setup_pending`` tells that the wizard is not finished,
and its value tells if step 3 is done: steps 1 and 2 set it to "libraries",
saving step 3 sets it to "invite", and "Go to dashboard" on the Done step
removes it. While it is set, /setup/ opens the first step that is not done.
Without it, /setup/ opens step 2 while no media server exists, and else the
dashboard.

Step 1 claims the ``admin_username`` setting with one conditional UPDATE, so
that only one of two requests at the same time makes the first admin.
"""

import logging
from functools import wraps
from typing import cast

from flask import (
    Blueprint,
    current_app,
    flash,
    get_template_attribute,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_babel import _
from flask_login import current_user, login_required
from sqlalchemy import or_, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError

from ...extensions import db, limiter
from ...forms.setup import AdminAccountForm
from ...models import (
    AdminAccount,
    Invitation,
    Library,
    MediaServer,
    Settings,
    WizardBundle,
)
from ...services import admin_identity, server_form
from ...services.invites import create_invite
from ...services.media.service import (
    scan_libraries_for_server,
    server_type_choices,
    upsert_scanned_libraries,
)
from ...services.public_url import public_link
from ...services.wizarr_cloud import cloud_link
from ..auth.sessions import sign_in

setup_bp = Blueprint("setup", __name__, url_prefix="/setup")

ADMIN_KEY = "admin_username"
PENDING_KEY = "setup_pending"
# The values of setup_pending: where /setup/ resumes when a server exists.
RESUME_LIBRARIES = "libraries"
RESUME_INVITE = "invite"
# The expiry choices of the first invitation (as in the create-invite sheet).
EXPIRY_CHOICES = ("day", "week", "month", "never")
DEFAULT_EXPIRY = "week"


def _setting(key: str) -> Settings | None:
    return Settings.query.filter_by(key=key).first()


def _admin_username() -> str | None:
    """The name of the first admin. It stays when the accounts are removed."""
    setting = _setting(ADMIN_KEY)
    return setting.value if setting else None


def _claim_first_admin(username: str) -> bool:
    """Write *username* as the first admin, if no other request did it first.

    Two visitors can send step 1 at the same time, and both see no admin
    account. The conditional UPDATE is atomic in the database, so only one
    request changes the row. The caller adds the account and commits, so the
    row and the account are saved together.
    """
    if _setting(ADMIN_KEY) is None:
        db.session.add(Settings(key=ADMIN_KEY, value=None))
        try:
            db.session.commit()
        except IntegrityError:
            # Another request added the row at the same time.
            db.session.rollback()
    claim = cast(
        CursorResult,
        db.session.execute(
            update(Settings)
            .where(Settings.key == ADMIN_KEY)
            .where(or_(Settings.value.is_(None), Settings.value == ""))
            .values(value=username)
            .execution_options(synchronize_session=False)
        ),
    )
    return claim.rowcount == 1


def _recovery_page():
    """Onboarding finished before, and the admin accounts were removed later.

    Only someone with access to the server may add one.
    """
    return (
        render_template(
            "login.html",
            error=_(
                "This Wizarr instance has no admin account. On the server, "
                "run the recovery tool and choose option 4 to create one."
            ),
            has_passkeys=False,
        ),
        403,
    )


def _resume_step() -> str | None:
    """The value of setup_pending: None when the wizard is finished."""
    setting = _setting(PENDING_KEY)
    return setting.value if setting and setting.value else None


def _set_resume_step(step: str | None) -> None:
    """Set where the wizard resumes, or None when it is finished. The caller commits."""
    setting = _setting(PENDING_KEY)
    if step is None:
        if setting is not None:
            db.session.delete(setting)
    elif setting is None:
        db.session.add(Settings(key=PENDING_KEY, value=step))
    else:
        setting.value = step


def _first_server() -> MediaServer | None:
    """The media server of the wizard: the first one."""
    return MediaServer.query.order_by(MediaServer.id).first()


def _next_step_url() -> str:
    """The URL of the first step that is not done, or of the dashboard."""
    if _first_server() is None:
        return url_for(".server")
    resume = _resume_step()
    if resume is None:
        return url_for("admin.dashboard")
    if resume != RESUME_INVITE:
        return url_for(".libraries")
    if Invitation.query.first() is None:
        return url_for(".invite")
    return url_for(".done")


def admin_step(view):
    """Steps 2 to 5: for a signed-in admin, after the first admin exists."""
    protected = login_required(view)

    @wraps(view)
    def wrapper(*args, **kwargs):
        if AdminAccount.query.first() is None:
            return redirect(url_for(".onboarding"))
        return protected(*args, **kwargs)

    return wrapper


@setup_bp.route("/", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def onboarding():
    # Step 1: the account of the first admin, only while no admin exists.
    if not AdminAccount.query.first():
        if _admin_username():
            return _recovery_page()
        form = AdminAccountForm()
        if form.validate_on_submit():
            account = AdminAccount()
            account.username = admin_identity.normalized(form.username.data)
            if form.password.data:
                account.set_password(form.password.data)

            # The onboarding check reads this setting. Only AdminAccount keeps
            # the password.
            if not _claim_first_admin(account.username):
                # Another request made the first admin a moment before.
                db.session.rollback()
                return _recovery_page()
            db.session.add(account)
            _set_resume_step(RESUME_LIBRARIES)
            db.session.commit()

            sign_in(account)
            flash(_("Admin account created – welcome!"), "success")
            return redirect(url_for(".passkey"))
        return render_template("setup/admin_account.html", form=form)

    # The other steps are for a signed-in admin.
    if not current_user.is_authenticated:
        return current_app.login_manager.unauthorized()  # ty: ignore[missing-attribute]
    return redirect(_next_step_url())


@setup_bp.get("/passkey")
@admin_step
def passkey():
    """Step 1, after the account: add a passkey now, or later."""
    return render_template("setup/passkey.html")


def _missing_server_fields(data: dict) -> str | None:
    """The error of a server form without a known type or a URL, or None."""
    types = {value for value, _label in server_type_choices()}
    missing = []
    if data.get("server_type") not in types:
        missing.append(_("Server Type"))
    if not (data.get("server_url") or "").strip():
        missing.append(_("Server URL"))
    if not missing:
        return None
    return _("Missing required fields: {fields}").format(fields=", ".join(missing))


@setup_bp.route("/server", methods=["GET", "POST"])
@admin_step
@limiter.limit("10 per minute", methods=["POST"])
def server():
    """Step 2: connect the first media server."""
    existing = _first_server()
    if existing is not None:
        # The wizard adds the first server only; Servers adds the others. A
        # second POST (a double click, the Back button) adds nothing.
        if request.method == "POST":
            return redirect(url_for(".libraries"))
        return render_template("setup/server.html", server=existing)

    error = None
    if request.method == "POST":
        data = request.form.to_dict()
        error = _missing_server_fields(data)
        if error is None:
            ok, error = server_form.check_connection(data)
            if ok:
                if not (data.get("server_name") or "").strip():
                    # The name of the type, as the type picker shows it.
                    label = get_template_attribute("public/macros.html", "server_label")
                    data["server_name"] = str(label(data["server_type"])).strip()
                server_form.create_server(data)
                # The libraries of the new server are not chosen yet.
                _set_resume_step(RESUME_LIBRARIES)
                db.session.commit()
                return redirect(url_for(".libraries"))
    return render_template(
        "setup/server.html",
        server=None,
        server_types=server_type_choices(),
        error=error,
        values=server_form.typed_values(request.form)
        if request.method == "POST"
        else {},
    )


@setup_bp.post("/server/test")
@admin_step
@limiter.limit("30 per minute")
def test_server():
    """The "Test connection" button of step 2: the result as a fragment."""
    data = request.form.to_dict()
    error = _missing_server_fields(data)
    ok = False
    if error is None:
        ok, error = server_form.check_connection(data)
    return render_template("setup/_connection_result.html", ok=ok, error=error)


@setup_bp.route("/libraries", methods=["GET", "POST"])
@admin_step
def libraries():
    """Step 3: the libraries that invitations give by default."""
    media_server = _first_server()
    if media_server is None:
        return redirect(url_for(".server"))

    error = None
    if request.method == "POST":
        chosen = set(request.form.getlist("libraries"))
        rows = Library.query.filter_by(server_id=media_server.id).all()
        if not chosen & {lib.external_id for lib in rows}:
            error = _("Choose at least one library.")
        else:
            for lib in rows:
                lib.enabled = lib.external_id in chosen
            # Step 3 is done. A finished wizard stays finished.
            if _resume_step() is not None:
                _set_resume_step(RESUME_INVITE)
            db.session.commit()
            return redirect(url_for(".invite"))
    return render_template("setup/libraries.html", server=media_server, error=error)


@setup_bp.post("/libraries/scan")
@admin_step
def scan_libraries():
    """Read the libraries of the server, as the server edit form does."""
    media_server = _first_server()
    if media_server is None:
        return "", 404
    error = None
    try:
        items, authoritative = scan_libraries_for_server(media_server)
    except Exception as exc:
        # The error text can contain text from the upstream reply, so it goes
        # to the log only.
        logging.warning("Library scan failed for server %s: %s", media_server.id, exc)
        error = _("Library scan failed")
    else:
        upsert_scanned_libraries(media_server, items, authoritative=authoritative)
        db.session.commit()
    libs = (
        Library.query.filter_by(server_id=media_server.id).order_by(Library.name).all()
    )
    return render_template("setup/_libraries.html", libs=libs, error=error)


def _guest_link(invitation: Invitation) -> str:
    """The link of *invitation* to copy and send."""
    return public_link(url_for("public.invite", code=invitation.code), request.host_url)


@setup_bp.route("/invite", methods=["GET", "POST"])
@admin_step
@limiter.limit("30 per minute", methods=["POST"])
def invite():
    """Step 4: the first invitation, with the link to copy."""
    media_server = _first_server()
    if media_server is None:
        return redirect(url_for(".server"))
    bundles = WizardBundle.query.order_by(WizardBundle.name).all()

    error = None
    if request.method == "POST":
        expires = request.form.get("expires")
        bundle_id = request.form.get("wizard_bundle_id", "")
        form = {
            "server_ids": [str(media_server.id)],
            "expires": expires if expires in EXPIRY_CHOICES else DEFAULT_EXPIRY,
            "unlimited": request.form.get("unlimited") == "true",
            "wizard_bundle_id": bundle_id
            if bundle_id in {str(b.id) for b in bundles}
            else None,
            # The defaults of the create-invite sheet: the server options.
            "allow_downloads": media_server.allow_downloads,
            "allow_live_tv": media_server.allow_live_tv,
        }
        try:
            invitation = create_invite(form)
        except ValueError as exc:
            error = str(exc)
        else:
            return redirect(url_for(".invite", created=invitation.code))

    created = None
    if code := request.args.get("created"):
        created = Invitation.query.filter_by(code=code).first()
    return render_template(
        "setup/invite.html",
        server=media_server,
        bundles=bundles,
        expiry=request.form.get("expires", DEFAULT_EXPIRY),
        created=created,
        link=_guest_link(created) if created else None,
        error=error,
    ), (400 if error else 200)


@setup_bp.get("/cloud")
@admin_step
def cloud():
    """After step 4: the idea of Wizarr Cloud, with a link. It saves nothing."""
    media_server = _first_server()
    if media_server is None:
        return redirect(url_for(".server"))
    return render_template(
        "setup/cloud.html", server=media_server, cloud_url=cloud_link("setup")
    )


@setup_bp.get("/done")
@admin_step
def done():
    """Step 5: what is set up, and what is still to do."""
    media_server = _first_server()
    libs = (
        Library.query.filter_by(server_id=media_server.id).all() if media_server else []
    )
    invitation = Invitation.query.order_by(Invitation.created.desc()).first()
    return render_template(
        "setup/done.html",
        server=media_server,
        library_count=len(libs),
        enabled_count=sum(1 for lib in libs if lib.enabled),
        # The scan of step 3 adds the rows; the step is done when it is saved.
        libraries_done=bool(libs) and _resume_step() != RESUME_LIBRARIES,
        invitation=invitation,
        link=_guest_link(invitation) if invitation else None,
    )


@setup_bp.post("/finish")
@admin_step
def finish():
    """'Go to dashboard': the wizard is finished."""
    _set_resume_step(None)
    db.session.commit()
    return redirect(url_for("admin.dashboard"))

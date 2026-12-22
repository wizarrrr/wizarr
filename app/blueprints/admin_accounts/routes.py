from typing import cast

from flask import (
    Blueprint,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_babel import _
from flask_login import current_user, login_required, logout_user
from sqlalchemy import delete, func, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError

from app.blueprints.admin.routes import admin_bp
from app.blueprints.auth.sessions import is_current_admin, keep_signed_in
from app.extensions import db, limiter
from app.forms.admin import AdminCreateForm, AdminUpdateForm
from app.models import AdminAccount, WebAuthnCredential
from app.services import admin_identity
from app.services.password_policy import validate_password

admin_accounts_bp = Blueprint("admin_accounts", __name__, url_prefix="/settings/admins")


@admin_accounts_bp.route("", methods=["GET"])
@login_required
def list_admins():
    """Render list of admin accounts."""
    admins = AdminAccount.query.order_by(AdminAccount.username).all()
    if request.headers.get("HX-Request"):
        return render_template("settings/admins.html", admins=admins)
    return render_template("settings/admins.html", admins=admins)


def _dialog_form(html: str, dialog_body: str):
    """The form of a dialog in settings/admins.html.

    The form posts with #tab-body as its target, for the admin list after a
    save. A form with errors goes back to the dialog body instead.
    """
    response = make_response(html)
    if request.method == "POST" and request.headers.get("HX-Request"):
        response.headers["HX-Retarget"] = dialog_body
    return response


# ── Create ─────────────────────────────────────────────────────────────
@admin_accounts_bp.route("/create", methods=["GET", "POST"])
@login_required
def create_admin():
    form = AdminCreateForm()
    if form.validate_on_submit():
        if admin_identity.accounts_named(form.username.data):
            form.username.errors = [
                *list(form.username.errors),
                "Username already exists.",
            ]
        else:
            acc = AdminAccount()
            acc.username = admin_identity.normalized(form.username.data)
            if form.password.data:
                acc.set_password(form.password.data)
            db.session.add(acc)
            db.session.commit()
            flash(_("Admin created"), "success")
            return redirect(url_for("admin_accounts.list_admins"))
    # GET or POST-with-errors: render modal
    return _dialog_form(
        render_template("modals/create-admin.html", form=form), "#create-admin-body"
    )


# ── Edit ───────────────────────────────────────────────────────────────
@admin_accounts_bp.route("/<int:admin_id>/edit", methods=["GET", "POST"])
@login_required
def edit_admin(admin_id):
    acc = db.get_or_404(AdminAccount, admin_id)
    form = AdminUpdateForm(obj=acc)
    if form.validate_on_submit():
        # Username uniqueness check, in any form (admin_identity). An account
        # can keep its name when another account has the same name.
        renamed = not admin_identity.same_name(form.username.data, acc.username)
        others = [
            a for a in admin_identity.accounts_named(form.username.data) if a != acc
        ]
        if renamed and others:
            form.username.errors = [
                *list(form.username.errors),
                "Username already taken",
            ]
        else:
            acc.username = admin_identity.normalized(form.username.data)
            if form.password.data:
                acc.set_password(form.password.data)
            db.session.commit()
            # A new password ends the other sessions of the account.
            if form.password.data and is_current_admin(acc):
                keep_signed_in()
            flash(_("Admin updated"), "success")
            return redirect(url_for("admin_accounts.list_admins"))
    return _dialog_form(
        render_template("modals/edit-admin.html", form=form, admin=acc),
        "#edit-admin-body",
    )


# ── Delete ─────────────────────────────────────────────────────────────
@admin_accounts_bp.route("/", methods=["DELETE"])
@login_required
def delete_admin():
    """Delete an admin account and return updated list for HTMX requests.

    The last admin account stays: without it, only the recovery tool on the
    server can add an admin again.
    """
    admin_id = request.args.get("delete", "")
    error = None
    signed_out = False

    account = (
        db.session.get(AdminAccount, int(admin_id)) if admin_id.isdigit() else None
    )
    if account is not None:
        deleting_self = is_current_admin(account)
        account_id = account.id
        try:
            # The passkeys of the account go with it, in the same transaction.
            db.session.execute(
                delete(WebAuthnCredential)
                .where(WebAuthnCredential.admin_account_id == account_id)
                .execution_options(synchronize_session=False)
            )
            # One statement, so that two admins cannot delete the last two
            # accounts at the same time.
            result = cast(
                CursorResult,
                db.session.execute(
                    delete(AdminAccount)
                    .where(
                        AdminAccount.id == account_id,
                        select(func.count(AdminAccount.id)).scalar_subquery() > 1,
                    )
                    .execution_options(synchronize_session=False)
                ),
            )
            if result.rowcount == 0:
                db.session.rollback()
                error = _("You cannot delete the last admin account.")
            else:
                db.session.commit()
                if deleting_self:
                    logout_user()
                    signed_out = True
        except IntegrityError:
            # Other rows (such as API keys) still belong to the account.
            db.session.rollback()
            error = _(
                "Other data, such as API keys, still belongs to this admin "
                "account. Remove it first, then delete the account."
            )

    if signed_out:
        if request.headers.get("HX-Request"):
            response = make_response("")
            response.headers["HX-Redirect"] = url_for("auth.login")
            return response
        return redirect(url_for("auth.login"))

    # If the request came from HTMX, send back the refreshed admins partial so the
    # client can swap it in seamlessly (keeping the UI in sync without a full page reload).
    if request.headers.get("HX-Request"):
        admins = AdminAccount.query.order_by(AdminAccount.username).all()
        return render_template("settings/admins.html", admins=admins, error=error)

    if error:
        admins = AdminAccount.query.order_by(AdminAccount.username).all()
        return render_template("settings/admins.html", admins=admins, error=error), 400

    # Non-HTMX fall-back: redirect back to the list page
    return redirect(url_for("admin_accounts.list_admins"))


# Add a route for user profile that's not under the settings prefix


@admin_bp.route("/profile", methods=["GET"])
@login_required
def user_profile():
    """Render user profile page."""
    return render_template("profile.html")


@admin_bp.route("/profile/change-password", methods=["POST"])
@login_required
@limiter.limit("10 per minute;50 per hour")
def change_password():
    """Change user password with HTMX response."""

    if not isinstance(current_user, AdminAccount):
        return render_template(
            "settings/passkeys/password_result.html",
            error="Only admin accounts can change passwords",
        )

    current_password = request.form.get("current_password")
    new_password = request.form.get("new_password")
    confirm_password = request.form.get("confirm_password")

    # Validation
    if not current_password or not new_password or not confirm_password:
        return render_template(
            "settings/passkeys/password_result.html",
            error="All password fields are required",
        )

    if new_password != confirm_password:
        return render_template(
            "settings/passkeys/password_result.html", error="New passwords do not match"
        )

    if not current_user.check_password(current_password):
        return render_template(
            "settings/passkeys/password_result.html",
            error="Current password is incorrect",
        )

    if errors := validate_password(new_password):
        return render_template(
            "settings/passkeys/password_result.html",
            error=errors,
        )

    try:
        current_user.set_password(new_password)
        db.session.commit()
        # The new password ends the other sessions of the account.
        keep_signed_in()
        return render_template(
            "settings/passkeys/password_result.html",
            success="Password changed successfully",
        )
    except Exception:
        db.session.rollback()
        return render_template(
            "settings/passkeys/password_result.html", error="Failed to change password"
        )


@admin_accounts_bp.route("/<int:admin_id>/reset-passkeys", methods=["POST"])
@login_required
def reset_passkeys(admin_id):
    """Reset all passkeys for a specific admin account."""
    admin = db.get_or_404(AdminAccount, admin_id)

    try:
        # Delete all passkeys for this admin and end their other sessions
        WebAuthnCredential.query.filter_by(admin_account_id=admin_id).delete()
        admin.rotate_session_token()
        db.session.commit()
        if is_current_admin(admin):
            keep_signed_in()
        flash(
            _("All passkeys for {} have been reset").format(admin.username), "success"
        )
    except Exception:
        db.session.rollback()
        flash(_("Failed to reset passkeys for {}").format(admin.username), "error")

    return redirect(url_for("admin_accounts.list_admins"))


@admin_accounts_bp.route("/<int:admin_id>/passkeys", methods=["GET"])
@login_required
def admin_passkeys(admin_id):
    """View passkeys for a specific admin account."""
    admin = db.get_or_404(AdminAccount, admin_id)
    passkeys = WebAuthnCredential.query.filter_by(admin_account_id=admin_id).all()

    if request.headers.get("HX-Request"):
        return render_template(
            "settings/passkeys/admin_passkeys.html", admin=admin, passkeys=passkeys
        )
    return render_template(
        "settings/passkeys/admin_passkeys.html", admin=admin, passkeys=passkeys
    )

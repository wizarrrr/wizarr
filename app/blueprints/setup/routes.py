# app/blueprints/setup/routes.py
from flask import Blueprint, flash, redirect, render_template, session, url_for
from flask_babel import _

from ...extensions import db, limiter
from ...forms.setup import AdminAccountForm
from ...models import AdminAccount, MediaServer, Settings
from ...services import admin_identity
from ..auth.sessions import sign_in

setup_bp = Blueprint("setup", __name__, url_prefix="/setup")


def _settings_as_dict():
    """All settings as {key: Settings instance}."""
    return {s.key: s for s in Settings.query.all()}


def _ensure_keys_exist():
    """Insert missing rows so later code can rely on them."""
    default_keys = [
        "server_type",
        "admin_username",
        "server_verified",
        "server_url",
        "api_key",
        "server_name",
        "libraries",
        "overseerr_url",
        "ombi_api_key",
        "discord_id",
        "custom_html",
    ]
    for key in default_keys:
        if not Settings.query.filter_by(key=key).first():
            setting = Settings()
            setting.key = key
            setting.value = None
            db.session.add(setting)
    db.session.commit()


@setup_bp.route("/", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def onboarding():
    _ensure_keys_exist()
    s = _settings_as_dict()

    # ── Step 1: create admin account ───────────────────────────
    if not AdminAccount.query.first():
        if s["admin_username"].value:
            # Onboarding finished before, and the admin accounts were removed
            # later. Only someone with access to the server may add one.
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
        form = AdminAccountForm()
        if form.validate_on_submit():
            # Store credentials in new AdminAccount model
            account = AdminAccount()
            account.username = admin_identity.normalized(form.username.data)
            if form.password.data:
                account.set_password(form.password.data)
            db.session.add(account)

            # The onboarding check reads this setting. Only AdminAccount keeps
            # the password.
            s["admin_username"].value = account.username

            db.session.commit()

            sign_in(account)
            flash(_("Admin account created – welcome!"), "success")
            # → Redirect straight to admin dashboard instead of the onboarding wizard
            session["in_setup"] = True
            return redirect(url_for("admin.dashboard"))
        return render_template("setup/admin_account.html", form=form)

    # If admin already exists, check if a MediaServer exists
    if not MediaServer.query.first():
        session["in_setup"] = True
        return redirect(url_for("settings.page"))
    # Setup complete, go to admin
    return redirect(url_for("admin.dashboard"))

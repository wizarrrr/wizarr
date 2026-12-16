# app/blueprints/settings/routes.py
import base64
import logging

from flask import (
    Blueprint,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_babel import _
from flask_login import login_required

from app.services import outbound
from app.services.expiry import disable_or_delete_user_if_expired
from app.services.media.service import scan_libraries as scan_media

from ...extensions import db
from ...forms.general import GeneralSettingsForm
from ...forms.settings import SettingsForm
from ...models import Library, MediaServer, Settings
from ...services.media.service import check_server_connection

settings_bp = Blueprint("settings", __name__, url_prefix="/settings")


def _load_settings() -> dict:
    # Load all rows and build a dict
    settings = {s.key: s.value for s in Settings.query.all()}

    # Convert specific boolean fields from strings to booleans
    boolean_fields = ["allow_downloads", "allow_live_tv", "wizard_acl_enabled"]
    for field in boolean_fields:
        if field in settings and settings[field] is not None:
            settings[field] = str(settings[field]).lower() == "true"

    return settings


def _save_settings(data: dict) -> None:
    """Upsert each key/value in one go."""
    try:
        for key, value in data.items():
            # Convert boolean values to "true"/"false" strings
            if isinstance(value, bool):
                value = "true" if value else "false"

            setting = Settings.query.filter_by(key=key).first()
            if setting:
                setting.value = value
            else:
                setting = Settings()
                setting.key = key
                setting.value = value
                db.session.add(setting)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def _check_server_connection(data: dict) -> tuple[bool, str]:
    token = data.get("api_key") or ""
    if data["server_type"] == "romm" and not token:
        # Derive token from supplied credentials if api_key missing
        username = data.get("server_username", "").strip()
        password = data.get("server_password", "").strip()
        if username and password:
            token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return check_server_connection(data["server_type"], data["server_url"], token)


@settings_bp.get("")
@settings_bp.get("/")
@login_required
def page():
    return render_template("settings/index.html")


@settings_bp.route("/server", methods=["GET", "POST"])
@login_required
def server_settings():
    setup_mode = bool(session.get("in_setup"))
    current = _load_settings()  # { key: value }

    # load all known libraries to build checkboxes
    all_libs = Library.query.order_by(Library.name).all()
    # turn comma-list into list of external_ids
    prechecked = set((current.get("libraries") or "").split(", "))

    form = SettingsForm(
        formdata=request.form if request.method == "POST" else None, data=current
    )

    if form.validate_on_submit():
        data = form.data.copy()

        chosen = set(request.form.getlist("libraries"))
        # Only update enabled state if at least one library is selected
        if chosen:
            for lib in Library.query:
                lib.enabled = lib.external_id in chosen
            db.session.commit()

        ok, error_msg = _check_server_connection(data)
        if not ok:
            # Add the error message to the form. WTForms declares errors as
            # tuple(), but validate_on_submit() has already set a list here.
            form.server_url.errors = [error_msg]  # ty: ignore[invalid-assignment]
            # HTMX‐render of the same form with errors
            return render_template(
                "settings/partials/server_form.html",
                form=form,
                all_libs=all_libs,
                prechecked=set(chosen),
                setup_mode=setup_mode,
            )

        # Check if a MediaServer already exists
        existing_server = MediaServer.query.first()
        if existing_server:
            # Update existing server
            existing_server.name = data["server_name"]
            existing_server.server_type = data["server_type"]
            existing_server.url = data["server_url"]
            existing_server.api_key = data.get("api_key")
            existing_server.external_url = data.get("external_url")
            existing_server.allow_downloads = bool(data.get("allow_downloads"))
            existing_server.allow_live_tv = bool(data.get("allow_live_tv"))
            existing_server.verified = True
            db.session.commit()
        else:
            # Create new server
            server = MediaServer()
            server.name = data["server_name"]
            server.server_type = data["server_type"]
            server.url = data["server_url"]
            server.api_key = data.get("api_key")
            server.external_url = data.get("external_url")
            server.allow_downloads = bool(data.get("allow_downloads"))
            server.allow_live_tv = bool(data.get("allow_live_tv"))
            server.verified = True
            db.session.add(server)
            db.session.commit()

        # persist into Settings
        data["server_verified"] = "true"
        _save_settings(data)
        flash(_("Settings saved successfully!"), "success")

        if setup_mode:
            # Only mark setup complete and redirect if this is the first server
            if MediaServer.query.count() == 1:
                # Setup complete: first server added, redirect to dashboard
                session.pop("in_setup", None)

            # HTMX requests honour HX-Redirect header, regular form POSTs need a
            # classic HTTP redirect.  Support both so users are never stuck on
            # the settings page after first-time setup.
            if request.headers.get("HX-Request"):
                resp = make_response("", 204)
                resp.headers["HX-Redirect"] = url_for("admin.dashboard")
                return resp
            return redirect(url_for("admin.dashboard"))
        # re-render form in normal mode
        prechecked = set(chosen)

    # GET or POST-with-errors: just re-render the partial
    if request.headers.get("HX-Request"):
        return render_template(
            "settings/partials/server_form.html",
            form=form,
            all_libs=all_libs,
            prechecked=prechecked,
            setup_mode=setup_mode,
        )

    # fallback: non‐HTMX GET → back to index
    return redirect(url_for("settings.page"))


@settings_bp.route("/scan-libraries", methods=["POST"])
@login_required
def scan_libraries():
    # 1) credentials: prefer form → fallback to DB
    s = {r.key: r.value for r in Settings.query.all()}
    stype = request.form.get("server_type") or s.get("server_type")
    url = request.form.get("server_url") or s.get("server_url")
    key = request.form.get("api_key") or s.get("api_key")

    if stype == "romm" and (not key):
        username = request.form.get("server_username")
        password = request.form.get("server_password")
        if username and password:
            key = base64.b64encode(f"{username}:{password}".encode()).decode()

    if not url or not key:
        missing_fields = []
        if not url:
            missing_fields.append(_("Server URL"))
        if not key:
            missing_fields.append(
                _("API Key") if stype != "romm" else _("Username/Password")
            )

        error_message = _("Missing required fields: {fields}").format(
            fields=", ".join(missing_fields)
        )
        return f"<div class='text-red-500 p-3 border border-red-300 rounded-lg bg-red-50 dark:bg-red-900 dark:border-red-700'><strong>{_('Error')}:</strong> {error_message}</div>"

    if problem := outbound.url_error(url):
        return f"<div class='text-red-500 p-3 border border-red-300 rounded-lg bg-red-50 dark:bg-red-900 dark:border-red-700'><strong>{_('Error')}:</strong> {problem}</div>"

    # 2) fetch upstream libraries
    try:
        raw = scan_media(url=url, token=key, server_type=stype)
        # unify into list of (external_id, display_name)
        items = raw.items() if isinstance(raw, dict) else [(name, name) for name in raw]
    except Exception as exc:
        # The error text can contain text from the upstream reply, so it goes
        # to the log only.
        logging.warning("Library scan failed: %s", exc)
        error_message = _("Library scan failed")
        return f"<div class='text-red-500 p-3 border border-red-300 rounded-lg bg-red-50 dark:bg-red-900 dark:border-red-700'><strong>{_('Error')}:</strong> {error_message}</div>"

    # 3) Replace the rows this legacy route owns and insert fresh ones.
    # Scoped to server_id IS NULL: this route predates multi-server support and
    # creates unbound rows, so an unscoped delete would also destroy libraries
    # belonging to real MediaServers and orphan the invite_libraries rows that
    # reference them.
    Library.query.filter_by(server_id=None).delete()
    db.session.flush()

    # Insert fresh libraries with correct external IDs
    for fid, name in items:
        lib = Library()
        lib.external_id = fid
        lib.name = name
        lib.enabled = True
        db.session.add(lib)
    db.session.commit()

    # 4) render checkboxes off our Library.enabled
    all_libs = Library.query.order_by(Library.name).all()
    return render_template("partials/library_checkboxes.html", libs=all_libs)


@settings_bp.route("/general", methods=["GET", "POST"])
@login_required
def general_settings():
    import os

    current = _load_settings()
    form = GeneralSettingsForm(
        formdata=request.form if request.method == "POST" else None, data=current
    )
    if form.validate_on_submit():
        data = form.data.copy()
        _save_settings(data)
        flash(_("Settings saved successfully!"), "success")
        # Reload settings from database and create a fresh form to display updated values
        current = _load_settings()
        form = GeneralSettingsForm(data=current)

    app_version = os.getenv("APP_VERSION", "dev")

    if request.headers.get("HX-Request"):
        return render_template(
            "settings/general.html", form=form, app_version=app_version
        )
    return redirect(url_for("settings.page"))


@settings_bp.route("/clean-expired-users", methods=["POST"])
@login_required
def clean_expired_users():
    """Manually trigger cleanup of all expired users."""
    try:
        processed_ids = disable_or_delete_user_if_expired()
        count = len(processed_ids)

        if count > 0:
            flash(
                _("Successfully cleaned {count} expired user(s).").format(count=count),
                "success",
            )
            logging.info("🧹 Manual cleanup: Processed %s expired users.", count)
        else:
            flash(_("No expired users found to clean."), "info")

        # Return the button HTML for HTMX swap
        return """
        <button type="button"
                hx-post="{url}"
                hx-target="#clean-expired-users-container"
                hx-swap="innerHTML"
                hx-indicator="#clean-expired-indicator"
                hx-confirm="{confirm}"
                class="inline-flex items-center px-4 py-2 bg-red-600 text-white rounded-lg hover:bg-red-700 focus:outline-none focus:ring-4 focus:ring-red-300 dark:focus:ring-red-800 text-sm font-medium shadow-xs transition-colors">
          <svg id="clean-expired-indicator" class="htmx-indicator w-4 h-4 mr-2 animate-spin" fill="none" viewBox="0 0 24 24">
            <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
            <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
          </svg>
          <svg class="w-4 h-4 mr-2 [.htmx-request_&]:hidden" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"></path>
          </svg>
          {label}
        </button>
        """.format(
            url=url_for("settings.clean_expired_users"),
            confirm=_(
                "Are you sure you want to clean all expired users? This action cannot be undone."
            ),
            label=_("Clean Expired Users"),
        )
    except Exception as exc:
        logging.exception("Failed to clean expired users: %s", exc)
        flash(
            _("Failed to clean expired users: {error}").format(error=str(exc)), "error"
        )
        return """
        <button type="button"
                hx-post="{url}"
                hx-target="#clean-expired-users-container"
                hx-swap="innerHTML"
                hx-indicator="#clean-expired-indicator"
                hx-confirm="{confirm}"
                class="inline-flex items-center px-4 py-2 bg-red-600 text-white rounded-lg hover:bg-red-700 focus:outline-none focus:ring-4 focus:ring-red-300 dark:focus:ring-red-800 text-sm font-medium shadow-xs transition-colors">
          <svg id="clean-expired-indicator" class="htmx-indicator w-4 h-4 mr-2 animate-spin" fill="none" viewBox="0 0 24 24">
            <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
            <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
          </svg>
          <svg class="w-4 h-4 mr-2 [.htmx-request_&]:hidden" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"></path>
          </svg>
          {label}
        </button>
        """.format(
            url=url_for("settings.clean_expired_users"),
            confirm=_(
                "Are you sure you want to clean all expired users? This action cannot be undone."
            ),
            label=_("Clean Expired Users"),
        )


# ────────────────────────────────────────────────────────────────────────────
# LDAP Settings Routes (2025-12)
# ────────────────────────────────────────────────────────────────────────────


@settings_bp.route("/ldap", methods=["GET", "POST"])
@login_required
def ldap_settings():
    """LDAP configuration page."""
    from app.forms.ldap import LDAPSettingsForm
    from app.models import LDAPConfiguration, LDAPGroup
    from app.services.ldap.encryption import encrypt_credential

    config = LDAPConfiguration.query.first()
    form = LDAPSettingsForm()

    # Populate admin group choices from synced LDAP groups
    groups = LDAPGroup.query.order_by(LDAPGroup.cn).all()
    group_choices = [("", "-- None --")] + [(g.dn, g.cn) for g in groups]
    form.admin_group_dn.choices = group_choices

    if form.validate_on_submit():
        if not config:
            config = LDAPConfiguration()
            db.session.add(config)

        # Update configuration from form
        config.enabled = form.enabled.data
        config.server_url = form.server_url.data
        config.use_tls = form.use_tls.data
        config.verify_cert = form.verify_cert.data
        config.service_account_dn = form.service_account_dn.data

        # Only update password if provided
        if form.service_account_password.data:
            config.service_account_password_encrypted = encrypt_credential(
                form.service_account_password.data
            )

        config.user_base_dn = form.user_base_dn.data
        config.user_search_filter = form.user_search_filter.data
        config.user_object_class = form.user_object_class.data
        config.user_sync_filter = form.user_sync_filter.data or None
        config.username_attribute = form.username_attribute.data
        config.email_attribute = form.email_attribute.data
        config.group_base_dn = form.group_base_dn.data
        config.group_object_class = form.group_object_class.data
        config.group_member_attribute = form.group_member_attribute.data
        config.allow_admin_bind = form.allow_admin_bind.data
        config.admin_group_dn = form.admin_group_dn.data

        db.session.commit()
        flash(_("LDAP configuration saved successfully"), "success")
        return render_template("settings/ldap.html", form=form, config=config)

    # Populate form with existing config
    if config and request.method == "GET":
        form.enabled.data = config.enabled
        form.server_url.data = config.server_url
        form.use_tls.data = config.use_tls
        form.verify_cert.data = config.verify_cert
        form.service_account_dn.data = config.service_account_dn
        form.user_base_dn.data = config.user_base_dn
        form.user_search_filter.data = config.user_search_filter
        form.user_object_class.data = config.user_object_class
        form.user_sync_filter.data = config.user_sync_filter
        form.username_attribute.data = config.username_attribute
        form.email_attribute.data = config.email_attribute
        form.group_base_dn.data = config.group_base_dn
        form.group_object_class.data = config.group_object_class
        form.group_member_attribute.data = config.group_member_attribute
        form.allow_admin_bind.data = config.allow_admin_bind
        form.admin_group_dn.data = config.admin_group_dn

    return render_template("settings/ldap.html", form=form, config=config)


@settings_bp.route("/ldap/test", methods=["POST"])
@login_required
def test_ldap_connection():
    """Test LDAP connection (HTMX endpoint)."""
    from app.forms.ldap import LDAPSettingsForm
    from app.models import LDAPConfiguration
    from app.services.ldap.client import LDAPClient
    from app.services.ldap.encryption import encrypt_credential

    # Try to get existing config for password fallback
    existing_config = LDAPConfiguration.query.first()

    config = LDAPConfiguration()
    form = LDAPSettingsForm()

    config.enabled = form.enabled.data
    config.server_url = form.server_url.data
    config.use_tls = form.use_tls.data
    config.verify_cert = form.verify_cert.data
    config.service_account_dn = form.service_account_dn.data

    # Use new password if provided, otherwise fall back to existing encrypted password
    if form.service_account_password.data:
        config.service_account_password_encrypted = encrypt_credential(
            form.service_account_password.data
        )
    elif existing_config:
        config.service_account_password_encrypted = (
            existing_config.service_account_password_encrypted
        )

    client = LDAPClient(config)
    success, message = client.test_connection()

    level = "success" if success else "error"
    return render_template("_partials/ldap_alert.html", level=level, message=message)


@settings_bp.route("/smtp", methods=["GET", "POST"])
@login_required
def smtp_settings():
    """SMTP configuration page."""
    from app.forms.smtp import SMTPSettingsForm, SMTPTestEmailForm
    from app.models import SMTPConfiguration
    from app.services.ldap.encryption import encrypt_credential

    config = SMTPConfiguration.query.first()
    form = SMTPSettingsForm()
    test_form = SMTPTestEmailForm()

    if form.validate_on_submit():
        if not config:
            config = SMTPConfiguration()
            db.session.add(config)

        config.enabled = form.enabled.data
        config.host = form.host.data
        config.port = form.port.data
        config.encryption = form.encryption.data
        config.username = form.username.data or None

        # Only update password if provided; blank keeps the existing one.
        if form.password.data:
            config.password_encrypted = encrypt_credential(form.password.data)

        config.from_email = form.from_email.data
        config.from_name = form.from_name.data or None
        config.reminder_days_before = form.reminder_days_before.data

        db.session.commit()
        flash(_("SMTP configuration saved successfully"), "success")
        return render_template(
            "settings/smtp.html", form=form, test_form=test_form, config=config
        )

    if config and request.method == "GET":
        form.enabled.data = config.enabled
        form.host.data = config.host
        form.port.data = config.port
        form.encryption.data = config.encryption
        form.username.data = config.username
        form.from_email.data = config.from_email
        form.from_name.data = config.from_name
        form.reminder_days_before.data = config.reminder_days_before
        # password field intentionally left blank on GET

    return render_template(
        "settings/smtp.html", form=form, test_form=test_form, config=config
    )


@settings_bp.route("/smtp/test", methods=["POST"])
@login_required
def test_smtp_connection():
    """Send a test email using the posted (not-yet-saved) SMTP settings."""
    from app.forms.smtp import SMTPSettingsForm, SMTPTestEmailForm
    from app.models import SMTPConfiguration
    from app.services.email import EmailSendError, send_test_email
    from app.services.ldap.encryption import encrypt_credential

    existing_config = SMTPConfiguration.query.first()
    form = SMTPSettingsForm()
    test_form = SMTPTestEmailForm()

    if not test_form.test_recipient_email.data:
        return render_template(
            "_partials/ldap_alert.html",
            level="error",
            message=_("Enter a recipient address for the test email."),
        )

    config = SMTPConfiguration()
    config.host = form.host.data
    config.port = form.port.data
    config.encryption = form.encryption.data
    config.username = form.username.data or None
    config.from_email = form.from_email.data
    config.from_name = form.from_name.data or None

    # Use the new password if provided, otherwise fall back to the stored one.
    if form.password.data:
        config.password_encrypted = encrypt_credential(form.password.data)
    elif existing_config:
        config.password_encrypted = existing_config.password_encrypted

    try:
        send_test_email(test_form.test_recipient_email.data, config)
        level = "success"
        message = _(
            "Test email sent to %(email)s", email=test_form.test_recipient_email.data
        )
    except EmailSendError as exc:
        level = "error"
        message = _("Failed to send test email: %(error)s", error=str(exc))

    return render_template("_partials/ldap_alert.html", level=level, message=message)


@settings_bp.route("/ldap/groups/sync", methods=["POST"])
@login_required
def sync_ldap_groups():
    """Synchronize LDAP groups into database (HTMX endpoint)."""
    from app.models import LDAPConfiguration, LDAPGroup
    from app.services.ldap.client import LDAPClient

    config = LDAPConfiguration.query.first()
    if not config or not config.enabled:
        return render_template(
            "_partials/ldap_alert.html",
            level="error",
            message=_("LDAP not configured or disabled"),
        )

    client = LDAPClient(config)
    groups = client.search_groups()

    if not groups:
        return render_template(
            "_partials/ldap_alert.html",
            level="warning",
            message=_("No groups found in LDAP"),
        )

    # Collect DNs from LDAP for stale detection
    ldap_dns = {g["dn"] for g in groups}

    # Remove stale groups no longer in LDAP
    stale_groups = LDAPGroup.query.filter(~LDAPGroup.dn.in_(ldap_dns)).all()
    for stale in stale_groups:
        db.session.delete(stale)

    # Upsert groups from LDAP
    synced_count = 0
    for group_data in groups:
        existing = LDAPGroup.query.filter_by(dn=group_data["dn"]).first()
        if existing:
            existing.cn = group_data["cn"]
            existing.description = group_data.get("description")
        else:
            group = LDAPGroup(
                dn=group_data["dn"],
                cn=group_data["cn"],
                description=group_data.get("description"),
            )
            db.session.add(group)
            synced_count += 1

    db.session.commit()

    # Get updated groups for admin dropdown (OOB swap)
    all_groups = LDAPGroup.query.order_by(LDAPGroup.cn).all()

    return render_template(
        "_partials/ldap_group_sync_result.html",
        synced_count=synced_count,
        total_count=len(groups),
        groups=all_groups,
    )


@settings_bp.route("/ldap/users/sync-all", methods=["POST"])
@login_required
def sync_all_ldap_users():
    """Automatically sync all users from LDAP and show unified user list.

    This imports all new LDAP users that don't exist in Wizarr yet,
    then returns the updated unified user list.
    """
    from app.models import LDAPConfiguration
    from app.services.ldap.user_sync import (
        find_local_user,
        import_ldap_user,
        list_ldap_users,
    )

    ldap_config = LDAPConfiguration.query.filter_by(enabled=True).first()
    if not ldap_config:
        return render_template(
            "_partials/ldap_alert.html",
            level="error",
            message=_("LDAP is not configured"),
        )

    # Get all LDAP users. On failure, result is the error message.
    success, result = list_ldap_users()
    if not success or isinstance(result, str):
        return render_template(
            "_partials/ldap_alert.html",
            level="error",
            message=_("Failed to list LDAP users: %(error)s", error=result),
        )

    ldap_users = result

    # Import each user that doesn't exist yet
    imported_count = 0
    skipped_count = 0
    errors: list[str] = []

    for ldap_user in ldap_users:
        username = ldap_user["username"]

        # Check if user already exists
        existing = find_local_user(username)
        if existing:
            skipped_count += 1
            continue

        # Import the user
        import_success, import_msg = import_ldap_user(username)
        if import_success:
            imported_count += 1
        else:
            errors.append(f"{username}: {import_msg}")

    return render_template(
        "_partials/ldap_user_sync_result.html",
        imported_count=imported_count,
        skipped_count=skipped_count,
        errors=errors,
    )

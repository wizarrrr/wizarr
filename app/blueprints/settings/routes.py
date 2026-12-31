# app/blueprints/settings/routes.py
import logging

from flask import (
    Blueprint,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_babel import _, ngettext
from flask_login import login_required

from app.services import email as guest_email
from app.services import outbound, server_form, smtp
from app.services.expiry import disable_or_delete_user_if_expired
from app.services.media.service import scan_libraries as scan_media

from ...extensions import db
from ...forms.general import GeneralSettingsForm, MailingSettingsForm
from ...models import Library, Settings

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


# The sub-pages that a link from another section can open: /settings?tab=<name>.
LINKED_TABS = ("mailing", "wizard")


@settings_bp.get("")
@settings_bp.get("/")
@login_required
def page():
    tab = request.args.get("tab")
    return render_template(
        "settings/index.html", first_tab=tab if tab in LINKED_TABS else "general"
    )


@settings_bp.route("/scan-libraries", methods=["POST"])
@login_required
def scan_libraries():
    # 1) credentials: prefer form → fallback to DB
    s = {r.key: r.value for r in Settings.query.all()}
    stype = request.form.get("server_type") or s.get("server_type")
    typed = {**request.form.to_dict(), "server_type": stype}
    server_form.read_connection(typed)
    url = typed["server_url"] or s.get("server_url")
    key = typed.get("api_key") or s.get("api_key")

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
        form = GeneralSettingsForm(formdata=None, data=current)

    app_version = os.getenv("APP_VERSION", "dev")

    if request.headers.get("HX-Request"):
        return render_template(
            "settings/general.html", form=form, app_version=app_version
        )
    return redirect(url_for("settings.page"))


@settings_bp.route("/mailing", methods=["GET", "POST"])
@login_required
def mailing_settings():
    form = MailingSettingsForm(
        formdata=request.form if request.method == "POST" else None,
        data=guest_email.get_smtp_settings(),
    )
    if form.validate_on_submit():
        guest_email.save_smtp_settings(form.data)
        flash(_("Mailing settings saved successfully!"), "success")
        form = MailingSettingsForm(formdata=None, data=guest_email.get_smtp_settings())

    if request.headers.get("HX-Request"):
        return render_template(
            "settings/mailing.html",
            form=form,
            has_saved_password=guest_email.has_smtp_password(),
            failure=guest_email.last_failure(),
        )
    if request.method == "POST":
        return redirect(url_for("settings.mailing_settings"))
    return render_template("settings/index.html", first_tab="mailing")


@settings_bp.route("/mailing/test", methods=["POST"])
@login_required
def send_test_email():
    """Send a test email with the settings of the form, saved or not (htmx)."""
    form = MailingSettingsForm()
    form.smtp_enabled.data = True  # a test needs the host and the sender
    address = request.form.get("test_address", "").strip()
    error = None
    if not form.validate():
        name, [problem, *_others] = next(iter(form.errors.items()))
        problem = f"{form[name].label.text}: {problem}"
    elif not guest_email.is_address(address):
        problem = _("Enter one email address for the test.")
    else:
        error = guest_email.send_test_email(form.data, address)
        problem = smtp.REASONS[error.reason] if error else None
        if error is None:
            guest_email.clear_failure()
    return render_template(
        "_partials/test_email_result.html",
        address=address,
        problem=problem,
        answer=error.answer if error else "",
    )


@settings_bp.route("/clean-expired-users", methods=["POST"])
@login_required
def clean_expired_users():
    """Manually trigger cleanup of all expired users.

    The response is the result message, which htmx shows under the button.
    """
    try:
        processed_ids = disable_or_delete_user_if_expired()
        count = len(processed_ids)

        if count > 0:
            message = ngettext(
                "Successfully cleaned %(num)d expired user.",
                "Successfully cleaned %(num)d expired users.",
                count,
            )
            tone = "success"
            logging.info("🧹 Manual cleanup: Processed %s expired users.", count)
        else:
            message = _("No expired users found to clean.")
            tone = "info"
    except Exception as exc:
        logging.exception("Failed to clean expired users: %s", exc)
        message = _("Failed to clean expired users: {error}").format(error=str(exc))
        tone = "danger"

    return render_template(
        "_partials/clean_expired_result.html", message=message, tone=tone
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


# ────────────────────────────────────────────────────────────────────────────
# Authentik Settings Routes
# ────────────────────────────────────────────────────────────────────────────


def _authentik_page(form):
    from app.services.public_url import browser_base, public_link

    return render_template(
        "settings/authentik.html",
        form=form,
        return_url=public_link(url_for("public.authentik_return"), browser_base()),
    )


@settings_bp.route("/authentik", methods=["GET", "POST"])
@login_required
def authentik_settings():
    """The Authentik server where invited guests make their account."""
    from app.forms.authentik import AuthentikSettingsForm
    from app.models import AuthentikConfiguration
    from app.services.ldap.encryption import encrypt_credential

    config = AuthentikConfiguration.query.first()
    form = AuthentikSettingsForm()

    if form.validate_on_submit():
        if not config:
            config = AuthentikConfiguration()
            db.session.add(config)
        new_address = (config.base_url or "") != form.base_url.data
        config.enabled = form.enabled.data
        config.base_url = form.base_url.data
        config.enrollment_flow = form.enrollment_flow.data
        if form.api_token.data:
            config.api_token_encrypted = encrypt_credential(form.api_token.data)
        elif new_address:
            # A stored token never goes to an address it was not typed for.
            config.api_token_encrypted = None
        db.session.commit()
        flash(_("Authentik settings saved"), "success")
    elif config and request.method == "GET":
        form.enabled.data = config.enabled
        form.base_url.data = config.base_url
        form.enrollment_flow.data = config.enrollment_flow

    return _authentik_page(form)


@settings_bp.route("/authentik/test", methods=["POST"])
@login_required
def test_authentik_connection():
    """Test the values of the form (HTMX endpoint)."""
    from app.forms.authentik import AuthentikSettingsForm
    from app.models import AuthentikConfiguration
    from app.services.authentik.client import AuthentikClient, AuthentikError
    from app.services.ldap.encryption import decrypt_credential

    form = AuthentikSettingsForm()
    level, message = "error", _("Fill in the address and the enrollment flow.")
    if form.validate():
        token = form.api_token.data or ""
        config = AuthentikConfiguration.query.first()
        if not token and config and config.base_url == form.base_url.data:
            token = decrypt_credential(config.api_token_encrypted or "")
        try:
            AuthentikClient(form.base_url.data or "", token).check(
                form.enrollment_flow.data or ""
            )
        except AuthentikError as e:
            message = str(e)
        else:
            level, message = "success", _("Authentik answers and the flow exists.")
    return render_template("_partials/ldap_alert.html", level=level, message=message)

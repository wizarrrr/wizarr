from flask import current_app, session
from flask_babel import gettext as _
from flask_login import login_user
from sqlalchemy import func

from app.extensions import db
from app.models import AdminAccount, LDAPConfiguration, User, WebAuthnCredential
from app.services.ldap.client import LDAPClient

from . import two_factor


def handle_ldap_login(
    username: str, password: str, remember: bool = False
) -> tuple[bool, str]:
    """Sign in an admin with LDAP credentials.

    Only members of the configured admin group can sign in. For an account
    with a passkey, a correct LDAP password starts the passkey step
    (two_factor.start) and does not sign in: the result is True and the
    caller shows the 2FA page.
    """
    # Get LDAP configuration
    ldap_config = LDAPConfiguration.query.first()

    if not ldap_config or not ldap_config.enabled:
        return False, _("LDAP authentication is not enabled")

    if not ldap_config.allow_admin_bind:
        return False, _("LDAP admin authentication is not allowed")

    # LDAP admin sign-in needs an admin group: only its members are admins.
    if not ldap_config.admin_group_dn:
        return False, _(
            "LDAP admin sign-in needs an admin group. "
            "Set the Admin Group DN in the LDAP settings."
        )

    # Authenticate via LDAP
    client = LDAPClient(ldap_config)

    try:
        success, user_attrs = client.authenticate_user(username, password)

        if not success:
            current_app.logger.warning(
                "LDAP authentication failed for user: %r", username
            )
            return False, _("Invalid LDAP credentials")

        # Get user DN and attributes
        user_dn = user_attrs.get("dn")
        if not user_dn:
            current_app.logger.warning("LDAP user DN not found for user: %r", username)
            return False, _("User DN not found in LDAP response")
        # Check admin group membership
        groups = client.get_user_groups(user_dn)
        group_dns = [g.get("dn").lower() for g in groups if g.get("dn")]

        # Normalize admin group DN for comparison (case-insensitive)
        admin_group_dn_lower = ldap_config.admin_group_dn.lower()

        if admin_group_dn_lower not in group_dns:
            current_app.logger.warning(
                "User %r not in admin group. Required: %s, User groups: %s",
                username,
                ldap_config.admin_group_dn,
                [g.get("dn") for g in groups],
            )
            return False, _("User is not authorized as an administrator")

        # Find existing admin account by username
        # LDAP authentication allows logging into existing local accounts
        admin = AdminAccount.query.filter_by(username=username).first()

        if not admin:
            # An invitation can make directory users. Such a user never
            # becomes an admin through an LDAP sign-in.
            invited = User.query.filter(
                func.lower(User.username) == username.lower(),
                User.is_ldap_user.is_(True),
            ).first()
            if invited:
                current_app.logger.warning(
                    "Refused LDAP admin sign-in for invited LDAP user %r", username
                )
                return False, _("User is not authorized as an administrator")

            # Create new admin account if none exists
            admin = AdminAccount(username=username)
            admin.auth_source = "local"  # Default to local, can use both methods
            admin.password_hash = None  # No local password set initially
            admin.external_id = user_dn

            db.session.add(admin)
            db.session.commit()
            current_app.logger.info("Created new admin account %r via LDAP", username)
        # Update existing account with LDAP attributes
        # This syncs the external_id on every LDAP login
        elif admin.external_id != user_dn:
            current_app.logger.info(
                "Updating LDAP DN for account %r: %s -> %s",
                username,
                admin.external_id,
                user_dn,
            )
            admin.external_id = user_dn
            db.session.commit()

        # An account with a passkey needs it, also after an LDAP password.
        if WebAuthnCredential.query.filter_by(admin_account_id=admin.id).first():
            two_factor.start(admin.id, remember)
            current_app.logger.info(
                "LDAP password correct for %r, passkey step started", username
            )
            return True, _("Passkey required")

        # Log the user in
        login_user(admin)
        session.permanent = True

        current_app.logger.info(
            "LDAP admin login successful: %r (DN: %s)", username, user_dn
        )
        return True, _("Login successful")

    except Exception as e:
        current_app.logger.error("LDAP authentication error: %s", e)
        # Rollback any pending transaction
        db.session.rollback()
        return False, _("LDAP authentication failed")

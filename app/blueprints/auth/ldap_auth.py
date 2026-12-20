from flask import current_app, session
from flask_babel import gettext as _
from sqlalchemy import func

from app.extensions import db
from app.models import AdminAccount, LDAPConfiguration, User, WebAuthnCredential
from app.services import admin_identity
from app.services.ldap.client import LDAPClient

from . import two_factor
from .sessions import sign_in


def _first_rdn_value(dn: str, attribute: str) -> str:
    """The first value of the first RDN of *dn*, if its type is *attribute*.

    An RDN can have more than one value ("uid=jdoe+cn=John Doe"). Only the
    first value counts, and only a plain one: "" for a value with an escape
    (\\), with quotes, or in the hex form (#...).
    """
    end = len(dn)
    index = 0
    while index < len(dn):
        if dn[index] == "\\":
            index += 2
            continue
        if dn[index] in ",;+":
            end = index
            break
        index += 1
    kind, equals, value = dn[:end].partition("=")
    if not equals or kind.strip().casefold() != attribute.strip().casefold():
        return ""
    if "\\" in value or '"' in value or value.strip().startswith("#"):
        return ""
    return value


def _directory_name(attrs: dict, attribute: str, dn: str) -> str:
    """The username of the directory entry, never the name that was typed.

    The first value of the username attribute, else the value of that
    attribute in the first RDN of the DN. "" when neither gives a plain name.
    """
    value = attrs.get(attribute)
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if value is None or value == "":
        value = _first_rdn_value(dn or "", attribute)
    return admin_identity.normalized(str(value)) if value else ""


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

        # LDAP authentication allows logging into existing local accounts.
        # One directory user is one admin account: the account linked to the
        # DN, or the account with the directory name (admin_identity). The
        # typed name never selects an account: the search filter of the
        # directory can match it in another attribute.
        directory_name = _directory_name(
            user_attrs, ldap_config.username_attribute, user_dn
        )
        admin = admin_identity.pick(
            admin_identity.accounts_of_directory_user(user_dn, directory_name),
            user_dn,
        )

        if not admin and not directory_name:
            current_app.logger.warning(
                "Refused LDAP admin sign-in: the entry %s has no username", user_dn
            )
            return False, _(
                "The directory entry has no username. "
                "Check the username attribute in the LDAP settings."
            )

        if not admin:
            # An invitation can make directory users. Such a user never
            # becomes an admin through an LDAP sign-in.
            invited = User.query.filter(
                func.lower(User.username) == directory_name.lower(),
                User.is_ldap_user.is_(True),
            ).first()
            if invited:
                current_app.logger.warning(
                    "Refused LDAP admin sign-in for invited LDAP user %r", username
                )
                return False, _("User is not authorized as an administrator")

            # Create new admin account if none exists
            admin = AdminAccount(username=directory_name)
            admin.auth_source = "local"  # Default to local, can use both methods
            admin.password_hash = None  # No local password set initially
            admin.external_id = user_dn

            db.session.add(admin)
            db.session.commit()
            current_app.logger.info(
                "Created new admin account %r via LDAP", directory_name
            )
        # Update existing account with LDAP attributes
        # This syncs the external_id on every LDAP login
        elif admin.external_id != user_dn:
            current_app.logger.info(
                "Updating LDAP DN for account %r: %s -> %s",
                admin.username,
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
        sign_in(admin)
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

import logging
from typing import TYPE_CHECKING

from app.models import LDAPConfiguration

from .client import LDAPClient

if TYPE_CHECKING:
    from app.models import Invitation

logger = logging.getLogger(__name__)


class InvitationLDAPHandler:
    def __init__(self, invitation: "Invitation"):
        self.invitation = invitation
        self.config = LDAPConfiguration.query.first()
        # The entry that create_ldap_user() made with this handler.
        self.created_dn: str | None = None

    def should_create_ldap_user(self) -> bool:
        if not self.config or not self.config.enabled:
            return False

        # Only create LDAP user if explicitly opted in on the invitation
        return self.invitation.create_ldap_user is True

    def user_exists(self, username: str) -> bool:
        """Return True if the directory already has a user with this username.

        If the directory cannot be searched, return False. Then
        create_ldap_user() reports the error, and it never changes an entry
        that exists.
        """
        if not self.config:
            return False
        try:
            return LDAPClient(self.config).existing_user_dn(username) is not None
        except Exception:
            logger.exception("Cannot look up LDAP user %r", username)
            return False

    def create_ldap_user(
        self,
        username: str,
        email: str | None,
        password: str,
    ) -> tuple[bool, str]:
        if not self.should_create_ldap_user():
            return False, "LDAP user creation not enabled"

        try:
            client = LDAPClient(self.config)

            # Create the LDAP user
            success, result = client.create_user(
                username=username,
                email=email,
                password=password,
            )

            if not success:
                logger.error("Failed to create LDAP user: %s", result)
                return False, result

            user_dn = result
            self.created_dn = user_dn

            logger.info(
                "Successfully created LDAP user %s for invitation %s",
                user_dn,
                self.invitation.code,
            )
            return True, user_dn

        except Exception as e:
            logger.exception("Unexpected error creating LDAP user for invitation")
            return False, f"Unexpected error: {e}"

    def remove_created_user(self) -> bool:
        """Delete the entry that create_ldap_user() made with this handler.

        Call it when the signup made no media server account, so that a
        failed signup leaves no directory user. It never deletes another
        entry: without a successful create_ldap_user() on this handler, it
        does nothing. Return True when it deleted the entry.
        """
        if not self.created_dn or not self.config:
            return False

        try:
            success, message = LDAPClient(self.config).delete_user(self.created_dn)
        except Exception:
            logger.exception("Could not delete LDAP user %s", self.created_dn)
            return False
        if not success:
            logger.error("Could not delete LDAP user %s: %s", self.created_dn, message)
            return False

        logger.info(
            "Deleted LDAP user %s: the signup for invitation %s failed",
            self.created_dn,
            self.invitation.code,
        )
        self.created_dn = None
        return True

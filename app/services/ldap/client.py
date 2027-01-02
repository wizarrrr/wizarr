import logging
import ssl
from typing import Any

from ldap3 import ALL, BASE, SUBTREE, Connection, Server, Tls
from ldap3.core.exceptions import (
    LDAPBindError,
    LDAPException,
    LDAPInvalidDnError,
    LDAPSocketOpenError,
)
from ldap3.utils.conv import escape_filter_chars
from ldap3.utils.dn import escape_rdn

from app.models import LDAPConfiguration

from .encryption import decrypt_credential

logger = logging.getLogger(__name__)


def ldap_username(username: str) -> str:
    """Return the form of a username that Wizarr writes to and finds in LDAP.

    LLDAP rejects a DN that has uppercase letters. The uid attribute
    ignores case on LDAP servers, so a lowercase lookup also finds an entry
    that has uppercase letters.
    """
    return username.lower()


class LDAPClient:
    def __init__(self, config: LDAPConfiguration):
        self.config = config
        self._server = self._create_server()

    def _create_server(self) -> Server:
        tls_config = None
        if self.config.use_tls:
            validate = ssl.CERT_REQUIRED if self.config.verify_cert else ssl.CERT_NONE
            tls_config = Tls(validate=validate)

        return Server(
            self.config.server_url,
            use_ssl=self.config.use_tls,
            tls=tls_config,
            get_info=ALL,
        )

    def build_user_dn(self, username: str) -> str:
        """Build a lowercase user DN from a username, escaping special characters.

        LLDAP rejects an add request when the DN has an uppercase letter. Other
        servers compare DNs without case, so the lowercase DN names the same entry.
        """
        escaped_name = escape_rdn(ldap_username(username))
        dn = f"{self.config.username_attribute}={escaped_name},{self.config.user_base_dn}"
        return dn.lower()

    def test_connection(self) -> tuple[bool, str]:
        if not self.config.service_account_dn:
            return False, "Service account DN not configured"

        conn = None
        try:
            password = decrypt_credential(
                self.config.service_account_password_encrypted or ""
            )
            if not password:
                return False, "Service account password not configured"

            conn = Connection(
                self._server,
                user=self.config.service_account_dn,
                password=password,
                auto_bind=True,
            )
            return True, "Connection successful"

        except LDAPSocketOpenError as e:
            logger.warning("LDAP connection failed: %s", e)
            return False, f"Cannot connect to LDAP server: {e}"
        except LDAPBindError as e:
            logger.warning("LDAP bind failed: %s", e)
            return False, f"Authentication failed: {e}"
        except LDAPException as e:
            logger.exception("LDAP test connection error")
            return False, f"LDAP error: {e}"
        except Exception as e:
            logger.exception("Unexpected error testing LDAP connection")
            return False, f"Unexpected error: {e}"
        finally:
            if conn:
                conn.unbind()

    def authenticate_user(self, username: str, password: str) -> tuple[bool, dict]:
        conn = None
        try:
            # Search for user DN first
            user_dn = self.find_user_dn(username)
            if not user_dn:
                return False, {}

            # Attempt bind with user credentials
            conn = Connection(
                self._server,
                user=user_dn,
                password=password,
                auto_bind=True,
            )

            # Fetch user attributes
            attrs = self._fetch_user_attributes(conn, user_dn)
            return True, attrs

        except LDAPBindError:
            logger.info("LDAP authentication failed for user: %r", username)
            return False, {}
        except LDAPException:
            logger.exception("LDAP authentication error for user: %r", username)
            return False, {}
        finally:
            if conn:
                conn.unbind()

    def find_user_dn(self, username: str) -> str | None:
        """Search for a user's DN by username."""
        conn = None
        try:
            conn = self.service_connection()
            if not conn:
                return None

            # Escape username to prevent LDAP injection
            escaped_username = escape_filter_chars(ldap_username(username))
            search_filter = self.config.user_search_filter.replace(
                "{username}", escaped_username
            )

            conn.search(
                search_base=self.config.user_base_dn,
                search_filter=search_filter,
                search_scope=SUBTREE,
                attributes=[self.config.username_attribute],
            )

            if conn.entries:
                return str(conn.entries[0].entry_dn)

            return None

        except LDAPException:
            logger.exception("Error searching for user DN")
            return None
        finally:
            if conn:
                conn.unbind()

    def _fetch_user_attributes(self, conn: Connection, user_dn: str) -> dict:
        attributes = [
            self.config.username_attribute,
            self.config.email_attribute,
        ]

        conn.search(
            search_base=user_dn,
            search_filter="(objectClass=*)",
            search_scope=BASE,
            attributes=attributes,
        )

        if not conn.entries:
            return {"dn": user_dn}

        entry = conn.entries[0]
        attrs: dict[str, Any] = {"dn": user_dn}

        # Extract attributes safely
        for attr in attributes:
            if hasattr(entry, attr):
                value = getattr(entry, attr).value
                # A multi-valued attribute gives a list: use its first value.
                if isinstance(value, list):
                    value = value[0] if value else None
                attrs[attr] = str(value) if value else None

        return attrs

    def existing_user_dn(self, username: str) -> str | None:
        """Return the DN of the entry that already has this username, or None.

        Raise LDAPException if the directory cannot be searched, so that a
        caller cannot mistake an unknown result for "no such user".
        """
        conn = self.service_connection()
        if not conn:
            raise LDAPException("Cannot connect to LDAP server")
        try:
            return self._existing_user_dn(conn, username)
        finally:
            conn.unbind()

    def _existing_user_dn(self, conn: Connection, username: str) -> str | None:
        """Search the whole user base for an entry that has this username.

        The filter matches the username attribute and the login search
        filter, for the name as given and in lowercase. So an entry in a
        branch below the base DN, or with other letter case, also matches.
        """
        terms = []
        for name in sorted({ldap_username(username), username}):
            escaped = escape_filter_chars(name)
            terms.append(f"({self.config.username_attribute}={escaped})")
            if self.config.user_search_filter:
                terms.append(
                    self.config.user_search_filter.replace("{username}", escaped)
                )

        conn.search(
            search_base=self.config.user_base_dn,
            search_filter=f"(|{''.join(terms)})",
            search_scope=SUBTREE,
            attributes=[self.config.username_attribute],
        )
        if conn.entries:
            return str(conn.entries[0].entry_dn)
        if conn.result.get("result") != 0:
            raise LDAPException(f"User search failed: {conn.result.get('description')}")
        return None

    def create_user(
        self,
        username: str,
        email: str | None,
        password: str,
    ) -> tuple[bool, str]:
        """Create a new directory entry with this password.

        Never change an entry that exists: this method only adds new entries.
        """
        conn = None
        try:
            conn = self.service_connection()
            if not conn:
                return False, "Cannot connect to LDAP server"

            existing_dn = self._existing_user_dn(conn, username)
            if existing_dn:
                logger.warning(
                    "Not creating LDAP user %s: entry %s already exists",
                    username,
                    existing_dn,
                )
                return False, f"An LDAP user named {username} already exists"

            user_dn = self.build_user_dn(username)
            return self._create_new_user(conn, user_dn, username, email, password)

        except LDAPInvalidDnError as e:
            logger.exception("Invalid DN when creating user")
            return False, f"Invalid DN: {e}"
        except LDAPException as e:
            logger.exception("Error creating LDAP user")
            return False, f"LDAP error: {e}"
        finally:
            if conn:
                conn.unbind()

    def _create_new_user(
        self,
        conn: Connection,
        user_dn: str,
        username: str,
        email: str | None,
        password: str,
    ) -> tuple[bool, str]:
        attrs: dict[str, Any] = {
            "objectClass": [self.config.user_object_class],
            # LLDAP rejects a uid that is different from the uid in the DN.
            self.config.username_attribute: ldap_username(username),
        }
        if email:
            attrs[self.config.email_attribute] = email
        # inetOrgPerson inherits cn and sn as MUST attributes from person.
        # Servers that enforce the schema (389 DS, OpenLDAP, FreeIPA) reject
        # the add without them, while LLDAP does not check. The username is
        # the only value available for both, and a mapped attribute keeps its
        # configured value.
        attrs.setdefault("cn", username)
        attrs.setdefault("sn", username)

        success = conn.add(user_dn, attributes=attrs)
        if not success and not email:
            # LLDAP keeps addresses unique and stores no address as an empty
            # one, so it refuses the second entry without an address. Use the
            # address that a conversion to LDAP also gives.
            attrs[self.config.email_attribute] = f"{username}@ldap.local"
            success = conn.add(user_dn, attributes=attrs)
        if not success:
            return False, f"Failed to create user: {conn.result}"

        # Set password via RFC 3062 extended operation
        try:
            password_success = conn.extend.standard.modify_password(
                user_dn, None, password
            )
            if not password_success:
                logger.error(
                    "Failed to set password for new user %s. "
                    "Ensure service account is in lldap_password_manager group. Result: %s",
                    user_dn,
                    conn.result,
                )
                return (
                    False,
                    f"User created but password not set: {conn.result}",
                )
        except Exception as e:
            logger.exception("Password set failed for new user %s", user_dn)
            return False, f"User created but password set failed: {e}"

        logger.info("Created LDAP user with password: %s", user_dn)
        return True, user_dn

    def delete_user(self, user_dn: str) -> tuple[bool, str]:
        if not user_dn:
            return False, "User DN is required"

        conn = None
        try:
            conn = self.service_connection()
            if not conn:
                return False, "Cannot connect to LDAP server"

            success = conn.delete(user_dn)

            if not success:
                error_msg = f"Failed to delete LDAP user: {conn.result}"
                logger.error(error_msg)
                return False, error_msg

            logger.info("Deleted LDAP user: %s", user_dn)
            return True, "User deleted successfully"

        except LDAPInvalidDnError as e:
            logger.exception("Invalid DN when deleting user: %s", user_dn)
            return False, f"Invalid DN: {e}"
        except LDAPException as e:
            logger.exception("Error deleting LDAP user: %s", user_dn)
            return False, f"LDAP error: {e}"
        finally:
            if conn:
                conn.unbind()

    def change_password(self, user_dn: str, new_password: str) -> tuple[bool, str]:
        if not user_dn:
            return False, "User DN is required"

        if not new_password:
            return False, "New password is required"

        conn = None
        try:
            conn = self.service_connection()
            if not conn:
                return False, "Cannot connect to LDAP server"

            success = conn.extend.standard.modify_password(user_dn, None, new_password)

            if not success:
                error_msg = (
                    "Failed to change password. "
                    "Ensure service account is in lldap_password_manager group. "
                    f"Result: {conn.result}"
                )
                logger.error(error_msg)
                return False, error_msg

            logger.info("Changed password for LDAP user: %s", user_dn)
            return True, "Password changed successfully"

        except LDAPException as e:
            logger.exception("Error changing LDAP user password: %s", user_dn)
            return False, f"LDAP error: {e}"
        finally:
            if conn:
                conn.unbind()

    def search_groups(self) -> list[dict]:
        if not self.config.group_base_dn:
            logger.warning("group_base_dn not configured - cannot search for groups")
            return []

        conn = None
        try:
            conn = self.service_connection()
            if not conn:
                logger.error(
                    "Failed to establish service account connection for group search"
                )
                return []

            filter_str = f"(objectClass={self.config.group_object_class})"

            logger.info(
                "Searching for LDAP groups: base_dn=%s, filter=%s",
                self.config.group_base_dn,
                filter_str,
            )

            success = conn.search(
                search_base=self.config.group_base_dn,
                search_filter=filter_str,
                search_scope=SUBTREE,
                attributes=["cn"],
            )

            if not success:
                logger.warning(
                    "LDAP group search failed: %s (result: %s)",
                    conn.result.get("description", "Unknown error"),
                    conn.result,
                )
                return []

            logger.info("Found %d group entries", len(conn.entries))

            return [
                {
                    "dn": str(entry.entry_dn),
                    "cn": str(entry.cn.value) if hasattr(entry, "cn") else "",
                    "description": None,
                }
                for entry in conn.entries
            ]

        except LDAPException as e:
            logger.exception("Error searching LDAP groups: %s", e)
            return []
        finally:
            if conn:
                conn.unbind()

    def get_user_groups(self, user_dn: str) -> list[dict]:
        """Get groups where user is a member. Requires group_base_dn."""
        if not self.config.group_base_dn:
            logger.warning(
                "group_base_dn not configured - cannot check group membership. "
                "Configure Group Base DN in LDAP settings to enable group-based authorization."
            )
            return []

        conn = None
        try:
            conn = self.service_connection()
            if not conn:
                return []

            # The DN is a value in the filter: escape it like any other value.
            member = escape_filter_chars(user_dn)
            member_filter = f"({self.config.group_member_attribute}={member})"
            object_class_filter = f"(objectClass={self.config.group_object_class})"
            search_filter = f"(&{object_class_filter}{member_filter})"

            conn.search(
                search_base=self.config.group_base_dn,
                search_filter=search_filter,
                search_scope=SUBTREE,
                attributes=["cn"],
            )

            groups = [
                {
                    "dn": str(entry.entry_dn),
                    "cn": str(entry.cn.value) if hasattr(entry, "cn") else "",
                }
                for entry in conn.entries
            ]

            logger.info("Found %d groups for user %s", len(groups), user_dn)
            return groups

        except LDAPException:
            logger.exception("Error fetching user groups")
            return []
        finally:
            if conn:
                conn.unbind()

    def service_connection(self) -> Connection | None:
        """Create an authenticated connection using the service account."""
        try:
            if not self.config.service_account_dn:
                logger.error("Service account DN not configured")
                return None

            password = decrypt_credential(
                self.config.service_account_password_encrypted or ""
            )
            if not password:
                logger.error("Service account password not configured")
                return None

            return Connection(
                self._server,
                user=self.config.service_account_dn,
                password=password,
                auto_bind=True,
            )

        except LDAPException:
            logger.exception("Error connecting with service account")
            return None

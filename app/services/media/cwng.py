"""Calibre-Web NextGen (CWNG) integration.

CWNG v4.1.87 and later can issue a scoped service token
(``users:provision``). The token lists, creates, updates and deletes
ordinary reader accounts. It cannot see or change Guest, or accounts
with the admin, upload, edit, delete_books or auto-approve roles.
A guest that later gets one of those rights disappears from the token
list. Wizarr keeps that guest and tells the admin.

This client talks only to that API. Upstream Calibre-Web and
Calibre-Web-Automated have no such API.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import requests
import structlog
from flask_babel import gettext as _

from app.extensions import db
from app.models import Invitation, User
from app.services.invites import is_invite_valid
from app.services.media.client_base import (
    EMAIL_RE,
    NotConfirmedError,
    RestApiMixin,
    register_media_client,
)
from app.services.media.user_details import MediaUserDetails
from app.services.media.utils import (
    LibraryAccessHelper,
    StandardizedPermissions,
    create_standardized_user_details,
)

if TYPE_CHECKING:
    from collections.abc import Collection

USERS_PATH = "/api/v1/admin/users"


class CwngError(Exception):
    """CWNG refused the request. The message is safe to show the invitee."""


def _error_message(response: requests.Response | None) -> str:
    """Return the reason that CWNG gives in an error response."""
    if response is None:
        return _("Calibre-Web NextGen returned an error")
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if body.get("message"):
            return str(body["message"])
    return _(
        "Calibre-Web NextGen returned HTTP %(status)s", status=response.status_code
    )


def _roles_payload(allow_downloads: bool) -> dict[str, bool]:
    """Reader roles for a download-permission update.

    CWNG updates only the keys present in ``roles``. Leave ``passwd`` out
    so the Allow Downloads switch never grants it again after an admin
    removed it.
    """
    return {"viewer": True, "download": bool(allow_downloads)}


def _create_roles_payload(allow_downloads: bool) -> dict[str, bool]:
    """Reader roles for a new account.

    A fresh CWNG install gives a new user no rights, not even reading.
    ``passwd`` lets the reader change their own password. The token cannot
    grant admin, upload, edit or delete_books.
    """
    return {**_roles_payload(allow_downloads), "passwd": True}


def _download_allowed(remote_user: dict[str, Any]) -> bool:
    roles = remote_user.get("roles")
    if isinstance(roles, dict):
        return bool(roles.get("download"))
    return False


@register_media_client("cwng")
class CwngClient(RestApiMixin):
    """CWNG client that authenticates with a service token."""

    password_needs_special = True  # The default rules of CWNG.

    @classmethod
    def check_connection(cls, url: str, token: str) -> tuple[bool, str]:
        from app.services.servers import check_cwng

        return check_cwng(url, token)

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("url_key", "server_url")
        kwargs.setdefault("token_key", "api_key")
        super().__init__(*args, **kwargs)

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def libraries(self) -> dict[str, str]:
        """CWNG has no library mapping for a service token."""
        return {}

    def scan_libraries(
        self,
        url: str | None = None,  # noqa: ARG002
        token: str | None = None,  # noqa: ARG002
    ) -> dict[str, str]:
        """CWNG has no library mapping for a service token."""
        return {}

    def _list_users(self) -> list[dict[str, Any]]:
        payload = self.get(USERS_PATH).json()
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise ValueError(f"CWNG: unexpected {USERS_PATH} payload: {payload!r:.200}")
        items = payload["items"]
        users = []
        for item in items:
            if not isinstance(item, dict) or item.get("id") is None:
                raise ValueError("CWNG: a user in the list has no id")
            users.append(item)
        return users

    def _fetch_remote_users(self) -> dict[str, dict[str, Any]]:
        """Return the reader accounts the token can see, by id.

        Guest and trusted accounts are omitted by CWNG. A partial or
        unexpected payload raises, so the shared sync does not prune.
        A stored guest that is missing from this list is kept, not deleted.
        """
        remote = {str(user["id"]): user for user in self._list_users()}
        server_id = getattr(self, "server_id", None)
        if server_id:
            from app.services.cwng_unseen import forget_visible, remember

            forget_visible(server_id, set(remote))
            # An empty list skips prune in the shared sync, so the keep
            # hook below does not run. Record the guests here instead.
            if not remote:
                remember(self._get_server_users())
        return remote

    def _keys_not_to_prune(self, keys: set[str]) -> set[str]:
        """Keep every stored guest the token did not list.

        The token cannot tell a deleted reader from one that gained upload,
        edit, delete or admin rights. Both answer as missing.
        """
        server_id = getattr(self, "server_id", None)
        rows = (
            User.query.filter(User.server_id == server_id, User.token.in_(keys)).all()
            if server_id and keys
            else []
        )
        from app.services.cwng_unseen import remember

        remember(rows)
        return set(keys)

    def _new_user_row(self, remote_user: dict[str, Any]) -> User:
        return User(
            username=remote_user.get("name") or "cwng-user",
            email=remote_user.get("email") or "",
            code="cwng",
        )

    def _apply_remote_user(
        self,
        user: User,
        remote_user: dict[str, Any],
        context: Any,  # noqa: ARG002
    ) -> None:
        user.username = remote_user.get("name") or user.username
        user.email = remote_user.get("email") or user.email
        user.allow_downloads = _download_allowed(remote_user)
        user.allow_live_tv = False
        user.allow_camera_upload = False
        user.is_admin = False
        details = create_standardized_user_details(
            user_id=str(remote_user.get("id", user.token)),
            username=user.username,
            email=user.email or None,
            permissions=StandardizedPermissions.for_basic_server(
                "cwng",
                is_admin=False,
                allow_downloads=user.allow_downloads,
            ),
            library_access=LibraryAccessHelper.create_full_access(),
            is_enabled=True,
        )
        user.update_standardized_metadata(details)

    def create_user(
        self,
        username: str,
        password: str,
        email: str | None = None,
        allow_downloads: bool = False,
    ) -> str:
        """Create a CWNG reader and return the account id."""
        payload: dict[str, Any] = {
            "name": username,
            "password": password,
            "roles": _create_roles_payload(allow_downloads),
        }
        if email:
            payload["email"] = email
        try:
            response = self.post(USERS_PATH, json=payload)
        except requests.HTTPError as exc:
            response = exc.response
            status = getattr(response, "status_code", None)
            if status in {400, 403, 409}:
                raise CwngError(_error_message(response)) from exc
            raise
        body = response.json()
        user_id = body.get("id") if isinstance(body, dict) else None
        if user_id is None:
            raise ValueError("CWNG created a user without an id")
        return str(user_id)

    def update_user(self, user_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        """Update email, roles, language or password of a reader.

        CWNG answers with the account. Anything else, for example a sign-in
        page before CWNG, raises: then nothing was changed.
        """
        response = self.post(f"{USERS_PATH}/{user_id}", json=updates)
        body = response.json()
        if not isinstance(body, dict) or str(body.get("id")) != str(user_id):
            raise ValueError(f"CWNG did not confirm the update of user {user_id}")
        return body

    def enable_user(self, user_id: str) -> bool:  # noqa: ARG002
        structlog.get_logger().warning("CWNG does not support enabling users")
        return False

    def disable_user(self, user_id: str) -> bool:  # noqa: ARG002
        structlog.get_logger().warning(
            "CWNG does not support disabling users; expiry deletes the account"
        )
        return False

    def delete_user(self, user_id: str) -> None:
        """Delete a reader. Hidden accounts answer 404 and are left alone.

        CWNG confirms with a 204. A redirect to a sign-in page before CWNG
        gives a 200, but nothing was deleted then.
        """
        try:
            response = self.post(f"{USERS_PATH}/{user_id}/delete")
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", None)
            if status == 404:
                logging.warning(
                    "CWNG: user %s was not deleted (missing, or hidden from "
                    "the service token)",
                    user_id,
                )
                raise
            logging.error("CWNG: failed to delete user %s: %s", user_id, exc)
            raise
        if response.status_code != 204:
            raise NotConfirmedError(
                f"CWNG answered {response.status_code} to the delete of user {user_id}"
            )

    def delete_new_account(self, user_id: str, username: str) -> None:
        """Delete an account that ``create_user`` made a moment ago.

        For a join that could not store the row of the account. Without a row
        it has no expiry, and a retry finds the username taken. A failed
        delete is logged for the admin and not raised.
        """
        try:
            self.delete_user(user_id)
        except Exception as exc:
            logging.error(
                "CWNG: Wizarr created the account '%s', could not store it, "
                "and could not delete it (%s). Delete it in CWNG.",
                username,
                exc,
            )

    def get_user(self, user_id: str) -> dict[str, Any]:
        details = self.get_user_details(user_id)
        return {
            "id": details.user_id,
            "username": details.username,
            "email": details.email,
            "enabled": details.is_enabled,
        }

    def get_user_details(self, user_identifier: str | int) -> MediaUserDetails:
        user_id = str(user_identifier)
        raw_user = self._fetch_remote_users().get(user_id)
        if raw_user is None:
            raise ValueError(f"CWNG user not found: {user_id}")
        allow_downloads = _download_allowed(raw_user)
        return create_standardized_user_details(
            user_id=user_id,
            username=raw_user.get("name") or "Unknown",
            email=raw_user.get("email") or None,
            permissions=StandardizedPermissions.for_basic_server(
                "cwng",
                is_admin=False,
                allow_downloads=allow_downloads,
            ),
            library_access=LibraryAccessHelper.create_full_access(),
            is_enabled=True,
        )

    def reset_password(self, user_identifier: str, new_password: str) -> bool:
        """Set the password the user chose. Needs no mail on the CWNG side.

        A refused password raises ``CwngError`` with the reason of CWNG, for
        example its password rules.
        """
        try:
            self.update_user(user_identifier, {"password": new_password})
            return True
        except Exception as exc:
            response = getattr(exc, "response", None)
            if getattr(response, "status_code", None) == 400:
                raise CwngError(_error_message(response)) from exc
            logging.error(
                "CWNG: failed to reset password for user %s: %s",
                user_identifier,
                exc,
            )
            return False

    def update_user_permissions(
        self, _user_identifier: str, _permissions: dict[str, bool]
    ) -> bool:
        try:
            self.update_user(
                _user_identifier,
                {"roles": _roles_payload(_permissions.get("allow_downloads", False))},
            )
            return True
        except Exception as exc:
            logging.error(
                "CWNG: failed to update permissions for user %s: %s",
                _user_identifier,
                exc,
            )
            return False

    def now_playing(self) -> list[dict[str, Any]]:
        return []

    def statistics(self) -> dict[str, Any]:
        try:
            users = self._list_users()
            count = len(users)
        except Exception as exc:
            logging.error("Failed to get CWNG user stats: %s", exc)
            count = 0
        return {
            "library_stats": {},
            "user_stats": {"total_users": count, "active_sessions": 0},
            "server_stats": {
                "version": "Unknown",
                "transcoding_sessions": 0,
            },
            "content_stats": {},
        }

    def get_user_count(self) -> int:
        try:
            if hasattr(self, "server_id") and self.server_id:
                return User.query.filter_by(server_id=self.server_id).count()
            return len(self._list_users())
        except Exception as exc:
            logging.error("Failed to get CWNG user count: %s", exc)
            return 0

    def get_server_info(self) -> dict[str, Any]:
        return {
            "version": "Unknown",
            "transcoding_sessions": 0,
            "active_sessions": 0,
        }

    def get_readonly_statistics(self) -> dict[str, Any]:
        """Return the counts for the health check.

        This raises when CWNG does not answer or refuses the token, so that
        Home shows the server as offline.
        """
        self._list_users()
        user_count = self.get_user_count()
        server_info = self.get_server_info()
        return {
            "user_stats": {
                "total_users": user_count,
                "active_sessions": 0,
            },
            "server_stats": {
                "version": server_info.get("version", "Unknown"),
                "transcoding_sessions": 0,
            },
            "library_stats": {},
            "content_stats": {},
        }

    def get_recent_items(
        self,
        library_id: str | None = None,  # noqa: ARG002
        limit: int = 10,  # noqa: ARG002
        library_names: Collection[str] | None = None,  # noqa: ARG002
    ) -> list[dict]:
        return []

    def _invite_allow_downloads(self, invitation: Invitation | None) -> bool:
        if invitation is not None and invitation.allow_downloads is not None:
            return bool(invitation.allow_downloads)
        server = getattr(self, "server_row", None)
        return bool(getattr(server, "allow_downloads", False))

    def _do_join(
        self,
        username: str,
        password: str,
        confirm: str,
        email: str,
        code: str,
    ) -> tuple[bool, str]:
        if email and not EMAIL_RE.fullmatch(email):
            return False, "Invalid e-mail address."
        if not 8 <= len(password) <= 128:
            return False, "Password must be 8–128 characters."
        if password != confirm:
            return False, "Passwords do not match."

        ok, msg = is_invite_valid(code)
        if not ok:
            return False, msg

        existing = User.query.filter(
            self._same_name_or_email(username, email),
            User.server_id == getattr(self, "server_id", None),
        ).first()
        if existing:
            return False, "User or e-mail already exists."

        user_id = None
        try:
            invitation = Invitation.query.filter_by(code=code).first()
            user_id = self.create_user(
                username,
                password,
                email=email or None,
                allow_downloads=self._invite_allow_downloads(invitation),
            )

            from app.services.expiry import calculate_user_expiry

            expires = (
                calculate_user_expiry(invitation, getattr(self, "server_id", None))
                if invitation
                else None
            )
            self._create_user_with_identity_linking(
                {
                    "username": username,
                    "email": email or "",
                    "token": user_id,
                    "code": code,
                    "expires": expires,
                    "server_id": getattr(self, "server_id", None),
                    "allow_downloads": self._invite_allow_downloads(invitation),
                    "is_admin": False,
                }
            )
            db.session.commit()
            return True, ""
        except CwngError as exc:
            logging.warning("CWNG refused the sign-up: %s", exc)
            db.session.rollback()
            return False, str(exc)
        except Exception:
            logging.error("CWNG join error", exc_info=True)
            db.session.rollback()
            if user_id is not None:
                self.delete_new_account(user_id, username)
            return False, "An unexpected error occurred."

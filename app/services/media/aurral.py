"""Aurral media server client."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import requests
from sqlalchemy import or_

from app.extensions import db
from app.models import Invitation, User
from app.services.invites import is_invite_valid

from .client_base import (
    EMAIL_RE,
    RestApiMixin,
    get_http_session,
    register_media_client,
)
from .utils import (
    DateHelper,
    LibraryAccessHelper,
    StandardizedPermissions,
    create_standardized_user_details,
)

if TYPE_CHECKING:
    from app.services.media.user_details import MediaUserDetails

SERVICE_USERS = frozenset({"homeassistant", "seerrng", "shelftest", "api"})
STARTER_FLOW_TEMPLATES = ("discover-weekly", "release-radar")
DEFAULT_USER_PERMISSIONS: dict[str, bool] = {
    "accessPlaylists": True,
    "addArtist": True,
    "addAlbum": True,
    "changeMonitoring": False,
    "deleteArtist": False,
    "deleteAlbum": False,
    "deleteTrack": False,
}


class AurralUsernameExistsError(ValueError):
    """Raised when Aurral reports that a username already exists."""


class AurralValidationError(ValueError):
    """Raised when Aurral rejects user input (HTTP 400)."""


@register_media_client("aurral")
class AurralClient(RestApiMixin):
    """Client for the Aurral 3.0.1 music server REST API."""

    @classmethod
    def check_connection(cls, url: str, token: str) -> tuple[bool, str]:
        """Verify Aurral reachability and admin API key."""
        temp = cls.__new__(cls)
        temp.url = url.rstrip("/") if url else ""
        temp.token = token
        ok, message = temp.validate_connection()
        return (True, "") if ok else (False, message)

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("url_key", "server_url")
        kwargs.setdefault("token_key", "api_key")
        super().__init__(*args, **kwargs)
        if self.url:
            self.url = self.url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        """Return admin request headers using the x-api-key header."""
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self.token:
            headers["x-api-key"] = self.token
        return headers

    def _session_post(
        self,
        path: str,
        *,
        headers: dict[str, str],
        json: dict[str, Any] | None = None,
    ) -> requests.Response:
        """Send an unauthenticated or Bearer-authenticated POST without x-api-key."""
        if not self.url:
            raise ValueError("Media server URL is not configured")
        url = f"{self.url.rstrip('/')}{path}"
        return get_http_session().request(
            "POST",
            url,
            headers=headers,
            json=json,
            timeout=self.timeout,
        )

    @staticmethod
    def _extract_error(response: requests.Response, default: str) -> str:
        """Extract an error message from an Aurral JSON error response."""
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            error = body.get("error") or body.get("message")
            if error:
                return str(error)
        return default

    def validate_connection(self) -> tuple[bool, str]:
        """Check /api/health/live and prove admin key via GET /api/users."""
        if not self.url:
            return False, "Server URL is required"
        try:
            live_resp = self.get("/api/health/live")
            if live_resp.status_code != 200:
                return (
                    False,
                    f"Aurral health check returned HTTP {live_resp.status_code}",
                )

            if not self.token:
                return False, "API key is required"

            users_resp = self.get("/api/users")
            if users_resp.status_code in (401, 403):
                return False, "Invalid or non-admin API key"
            if users_resp.status_code != 200:
                return (
                    False,
                    f"Aurral users check returned HTTP {users_resp.status_code}",
                )
            return True, "Connection successful"
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", None)
            if status in (401, 403):
                return False, "Invalid or non-admin API key"
            return False, f"Aurral API error: HTTP {status}"
        except Exception as exc:
            logging.error("Aurral: connection validation failed – %s", exc)
            return False, f"Connection failed: {exc}"

    def libraries(self) -> dict[str, str]:
        """Return Aurral's single music library."""
        return {"music": "Music"}

    def scan_libraries(
        self,
        url: str | None = None,  # noqa: ARG002
        token: str | None = None,  # noqa: ARG002
    ) -> dict[str, str]:
        """Return Aurral's single music library."""
        return {"music": "Music"}

    def _fetch_raw_users(self) -> list[dict[str, Any]]:
        """Fetch raw user list from GET /api/users."""
        response = self.get("/api/users")
        data = response.json()
        if not isinstance(data, list):
            raise ValueError("Unexpected response format from Aurral /api/users")
        return [u for u in data if isinstance(u, dict)]

    def _fetch_managed_users(self) -> list[dict[str, Any]]:
        """Fetch Aurral users excluding admins and built-in service accounts."""
        return [
            u
            for u in self._fetch_raw_users()
            if u.get("role") != "admin" and u.get("username") not in SERVICE_USERS
        ]

    def list_users(self) -> list[User]:
        """Sync non-admin, non-service Aurral users into the local database."""
        server_id = getattr(self, "server_id", None)
        if server_id is None:
            return []

        try:
            remote_users = self._fetch_managed_users()
        except Exception as exc:
            logging.warning("Aurral: failed to list users – %s", exc)
            return []

        remote_by_id = {
            str(u["id"]): u for u in remote_users if u.get("id") is not None
        }

        known_users = User.query.filter(User.server_id == server_id).all()
        if self._skip_prune_on_empty_remote(not remote_by_id, known_users):
            return known_users

        try:
            users: list[User] = []
            rows_by_token: dict[str, User] = {}
            for local in known_users:
                if local.token in remote_by_id:
                    users.append(local)
                    rows_by_token.setdefault(local.token, local)
                else:
                    db.session.delete(local)

            for token, remote in remote_by_id.items():
                db_row = rows_by_token.get(token)
                if db_row is None:
                    db_row = User(
                        token=token,
                        username=remote.get("username", "aurral-user"),
                        email="",
                        code="empty",
                        server_id=server_id,
                    )
                    db.session.add(db_row)
                    users.append(db_row)
                else:
                    db_row.username = remote.get("username", db_row.username)

            for user in users:
                remote = remote_by_id[user.token]
                permissions = StandardizedPermissions.for_basic_server(
                    "aurral",
                    is_admin=remote.get("role") == "admin",
                    allow_downloads=bool(
                        (remote.get("permissions") or {}).get("addAlbum", True)
                    ),
                )
                user.allow_downloads = permissions.allow_downloads
                user.allow_live_tv = permissions.allow_live_tv
                user.allow_camera_upload = permissions.allow_camera_upload
                user.is_admin = permissions.is_admin
                user.is_disabled = remote.get("status", "active") != "active"

            db.session.commit()
        except Exception as exc:
            logging.error("Aurral: failed to sync users – %s", exc)
            db.session.rollback()
            return []
        return users

    def create_user(
        self,
        username: str,
        password: str,
        email: str = "",  # noqa: ARG002
        allow_downloads: bool = True,
    ) -> str:
        """Create a user on Aurral and return its string ID."""
        permissions = dict(DEFAULT_USER_PERMISSIONS)
        # the invite's download setting decides whether the user can add music
        permissions["addArtist"] = bool(allow_downloads)
        permissions["addAlbum"] = bool(allow_downloads)
        payload = {
            "username": username,
            "password": password,
            "role": "user",
            "permissions": permissions,
        }

        try:
            response = self.post("/api/users", json=payload)
        except requests.HTTPError as exc:
            resp = exc.response
            if resp is not None and resp.status_code == 409:
                msg = self._extract_error(resp, "Username already exists")
                raise AurralUsernameExistsError(msg) from exc
            if resp is not None and resp.status_code == 400:
                msg = self._extract_error(resp, "Invalid user request")
                raise AurralValidationError(msg) from exc
            raise

        if response.status_code == 409:
            raise AurralUsernameExistsError(
                self._extract_error(response, "Username already exists")
            )
        if response.status_code == 400:
            raise AurralValidationError(
                self._extract_error(response, "Invalid user request")
            )
        if response.status_code not in (200, 201):
            response.raise_for_status()
            raise ValueError(
                self._extract_error(
                    response, f"Aurral returned HTTP {response.status_code}"
                )
            )

        data = response.json()
        user_id = data.get("id") if isinstance(data, dict) else None
        if user_id is None:
            raise ValueError("No user ID returned from Aurral")
        return str(user_id)

    def update_user(self, user_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Pass through a PATCH to /api/users/<id>."""
        try:
            response = self.patch(f"/api/users/{user_id}", json=payload)
            text = getattr(response, "text", None)
            if text is not None and not str(text).strip():
                return {}
            data = response.json()
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            logging.error("Aurral: failed to update user %s – %s", user_id, exc)
            raise

    def enable_user(self, user_id: str) -> bool:
        """Enable a user account on Aurral."""
        try:
            response = self.patch(f"/api/users/{user_id}", json={"status": "active"})
            return response.status_code in (200, 204)
        except Exception as exc:
            logging.error("Aurral: failed to enable user %s – %s", user_id, exc)
            return False

    def disable_user(self, user_id: str) -> bool:
        """Disable a user account on Aurral."""
        try:
            response = self.patch(f"/api/users/{user_id}", json={"status": "disabled"})
            return response.status_code in (200, 204)
        except Exception as exc:
            logging.error("Aurral: failed to disable user %s – %s", user_id, exc)
            return False

    def reset_password(self, user_identifier: str, new_password: str) -> bool:
        """Reset a user's password on Aurral via admin PATCH."""
        try:
            response = self.patch(
                f"/api/users/{user_identifier}", json={"password": new_password}
            )
            return response.status_code in (200, 204)
        except Exception as exc:
            logging.error(
                "Aurral: failed to reset password for user %s – %s",
                user_identifier,
                exc,
            )
            return False

    def delete_user(self, user_identifier: str) -> None:
        """Delete an Aurral user, resolving username to ID when needed."""
        identifier = str(user_identifier)
        if identifier.isdigit():
            target_id = identifier
        else:
            target_id = None
            for user in self._fetch_raw_users():
                if user.get("username") == identifier and user.get("id") is not None:
                    target_id = str(user["id"])
                    break
            if not target_id:
                logging.warning(
                    "Aurral: could not resolve username '%s' to a user ID; skipping delete",
                    identifier,
                )
                return

        try:
            response = self.delete(f"/api/users/{target_id}")
            if response.status_code not in (200, 204):
                response.raise_for_status()
        except Exception as exc:
            logging.error("Aurral: failed to delete user %s – %s", target_id, exc)
            raise

    def get_user(self, user_identifier: str | int) -> dict[str, Any]:
        """Get user info in legacy dictionary format."""
        details = self.get_user_details(user_identifier)
        return {
            "id": details.user_id,
            "username": details.username,
            "email": details.email,
            "isActive": details.is_enabled,
            "createdAt": details.created_at.isoformat() + "Z"
            if details.created_at
            else None,
            "lastSeen": details.last_active.isoformat() + "Z"
            if details.last_active
            else None,
            "permissions": {"admin": details.is_admin},
        }

    def get_user_details(self, user_identifier: str | int) -> MediaUserDetails:
        """Get standardized user details from GET /api/users."""
        identifier = str(user_identifier)
        raw_users = self._fetch_raw_users()

        raw_user = None
        for user in raw_users:
            if str(user.get("id")) == identifier or user.get("username") == identifier:
                raw_user = user
                break

        if raw_user is None:
            raise ValueError(f"Aurral user not found: {identifier}")

        is_admin = raw_user.get("role") == "admin"
        is_enabled = raw_user.get("status", "active") == "active"
        permissions = StandardizedPermissions.for_basic_server(
            "aurral",
            is_admin=is_admin,
            allow_downloads=True,
        )
        library_access = LibraryAccessHelper.create_full_access()
        created_at = DateHelper.parse_iso_date(raw_user.get("createdAt"))
        last_active = DateHelper.parse_iso_date(raw_user.get("lastLoginAt"))

        return create_standardized_user_details(
            user_id=str(raw_user.get("id", identifier)),
            username=raw_user.get("username", identifier),
            email=None,
            permissions=permissions,
            library_access=library_access,
            created_at=created_at,
            last_active=last_active,
            is_enabled=is_enabled,
        )

    def _create_starter_playlists(self, username: str, password: str) -> None:
        """Log in briefly as the new user to seed starter playlist flows, then log out."""
        base_headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        try:
            login_resp = self._session_post(
                "/api/auth/login",
                headers=base_headers,
                json={"username": username, "password": password},
            )
            login_resp.raise_for_status()
            login_data = login_resp.json()
            user_token = (
                login_data.get("token") if isinstance(login_data, dict) else None
            )
            if not user_token:
                logging.warning(
                    "Aurral: starter playlist login returned no token for user '%s'",
                    username,
                )
                return
        except Exception as exc:
            logging.warning(
                "Aurral: starter playlist login failed for user '%s': %s",
                username,
                type(exc).__name__,
            )
            return

        auth_headers = {
            **base_headers,
            "Authorization": f"Bearer {user_token}",
        }
        try:
            for template_id in STARTER_FLOW_TEMPLATES:
                try:
                    flow_resp = self._session_post(
                        "/api/playlists/flows",
                        headers=auth_headers,
                        json={"templateId": template_id},
                    )
                    flow_resp.raise_for_status()
                except Exception as exc:
                    logging.warning(
                        "Aurral: starter playlist flow '%s' failed for user '%s': %s",
                        template_id,
                        username,
                        type(exc).__name__,
                    )
        finally:
            try:
                logout_resp = self._session_post(
                    "/api/auth/logout",
                    headers=auth_headers,
                )
                logout_resp.raise_for_status()
            except Exception as exc:
                logging.warning(
                    "Aurral: starter playlist logout failed for user '%s': %s",
                    username,
                    type(exc).__name__,
                )

    def _do_join(
        self,
        username: str,
        password: str,
        confirm: str,
        email: str,
        code: str,
    ) -> tuple[bool, str]:
        """Public invite flow for Aurral users."""
        if not 1 <= len(username) <= 50:
            return False, "Username must be 1-50 characters."
        if email and not EMAIL_RE.fullmatch(email):
            return False, "Invalid e-mail address."
        if not 8 <= len(password) <= 128:
            return False, "Password must be 8-128 characters."
        if password != confirm:
            return False, "Passwords do not match."

        ok, msg = is_invite_valid(code)
        if not ok:
            return False, msg

        server_id = getattr(self, "server_id", None)
        if server_id is None:
            return False, "Server configuration error"

        filters = [User.username == username]
        if email:
            filters.append(User.email == email)
        existing = User.query.filter(
            or_(*filters),
            User.server_id == server_id,
        ).first()
        if existing:
            return False, "User or e-mail already exists."

        try:
            inv = Invitation.query.filter_by(code=code).first()

            allow_downloads = getattr(inv, "allow_downloads", True)
            if allow_downloads is None:
                allow_downloads = True

            user_id = self.create_user(
                username, password, email=email, allow_downloads=allow_downloads
            )
            if not user_id:
                return False, "Failed to create user on server"

            from app.services.expiry import calculate_user_expiry

            expires = calculate_user_expiry(inv, server_id) if inv else None

            local = self._create_user_with_identity_linking(
                {
                    "token": user_id,
                    "username": username,
                    "email": email or "empty",
                    "code": code,
                    "expires": expires,
                    "server_id": server_id,
                }
            )
            local.allow_downloads = allow_downloads
            db.session.commit()
        except AurralUsernameExistsError:
            db.session.rollback()
            return False, "That music username is taken. Pick another username."
        except AurralValidationError as exc:
            db.session.rollback()
            return False, str(exc)
        except ValueError as exc:
            db.session.rollback()
            message = str(exc)
            if "already exists" in message.lower():
                return False, "That music username is taken. Pick another username."
            return False, message
        except Exception as exc:
            logging.error("Aurral join failed: %s", type(exc).__name__)
            db.session.rollback()
            return False, "Failed to create user"

        self._create_starter_playlists(username, password)
        return True, ""

    def now_playing(self) -> list[dict]:
        """Aurral does not expose playback sessions."""
        return []

    def get_user_count(self) -> int:
        """Return managed user count from GET /api/users without raising."""
        try:
            return len(self._fetch_managed_users())
        except Exception as exc:
            logging.warning("Aurral: failed to get user count – %s", exc)
            return 0

    def get_server_info(self) -> dict[str, Any]:
        """Return basic Aurral server metadata without raising."""
        return {
            "name": "Aurral",
            "version": "Unknown",
            "transcoding_sessions": 0,
            "active_sessions": 0,
        }

    def statistics(self) -> dict[str, Any]:
        """Return server statistics built from GET /api/users without raising."""
        try:
            return {
                "library_stats": {"total_libraries": 1},
                "user_stats": {
                    "total_users": self.get_user_count(),
                    "active_sessions": 0,
                },
                "server_stats": self.get_server_info(),
                "content_stats": {},
            }
        except Exception as exc:
            logging.warning("Aurral: failed to build statistics – %s", exc)
            return {
                "library_stats": {},
                "user_stats": {"total_users": 0, "active_sessions": 0},
                "server_stats": self.get_server_info(),
                "content_stats": {},
            }

    def get_readonly_statistics(self) -> dict[str, Any]:
        """Return lightweight statistics without database writes or raising."""
        try:
            server_info = self.get_server_info()
            return {
                "user_stats": {
                    "total_users": self.get_user_count(),
                    "active_sessions": server_info.get("active_sessions", 0),
                },
                "server_stats": server_info,
                "library_stats": {},
                "content_stats": {},
            }
        except Exception as exc:
            logging.warning("Aurral: failed to build readonly statistics – %s", exc)
            return {
                "user_stats": {"total_users": 0, "active_sessions": 0},
                "server_stats": self.get_server_info(),
                "library_stats": {},
                "content_stats": {},
            }

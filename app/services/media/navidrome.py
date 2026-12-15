from __future__ import annotations

import hashlib
import logging
import re
import secrets
import string
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import structlog
from sqlalchemy import or_

from app.extensions import db
from app.models import Invitation, User
from app.services.invites import is_invite_valid
from app.services.media.utils import (
    StandardizedPermissions,
    library_name_selected,
    newest_first,
)

from .client_base import RestApiMixin, register_media_client

if TYPE_CHECKING:
    from collections.abc import Collection

    from app.services.media.user_details import MediaUserDetails


@register_media_client("navidrome")
class NavidromeClient(RestApiMixin):
    """Navidrome wrapper using the Subsonic API.

    The user sync lists the users through the native REST API of Navidrome,
    because the Subsonic ``getUsers`` of Navidrome returns only the account
    that makes the request.
    """

    @classmethod
    def check_connection(cls, url: str, token: str) -> tuple[bool, str]:
        from app.services.servers import check_navidrome

        return check_navidrome(url, token)

    #: API prefix for Subsonic/OpenSubsonic endpoints
    API_PREFIX = "/rest"

    #: Account for the admin API calls. The stored API key is its password.
    ADMIN_USERNAME = "admin"

    #: The characters of a JWT. A token with other characters is not sent.
    _NATIVE_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")

    def __init__(self, *args, **kwargs):
        # Provide defaults for legacy compatibility
        kwargs.setdefault("url_key", "server_url")
        kwargs.setdefault("token_key", "api_key")

        super().__init__(*args, **kwargs)

        # Normalize URL
        if self.url:
            self.url = self.url.rstrip("/")

    def _generate_auth_params(self) -> dict[str, str]:
        """Generate authentication parameters for Subsonic API calls.

        Uses the recommended salted hash method for security.
        """
        if not self.token:
            raise ValueError("API token (password) is required for Navidrome")

        # A new salt for each request, from a CSPRNG so that it does not repeat
        salt = "".join(
            secrets.choice(string.ascii_letters + string.digits) for _ in range(16)
        )

        # Create MD5 hash of password + salt
        token_hash = hashlib.md5((self.token + salt).encode()).hexdigest()  # noqa: S324  # Required by Subsonic API specification

        return {
            "u": self.ADMIN_USERNAME,
            "t": token_hash,
            "s": salt,
            "v": "1.16.1",  # Supported API version
            "c": "wizarr",  # Client identifier
            "f": "json",  # Response format
        }

    def _subsonic_request(self, endpoint: str, params: dict | None = None) -> dict:
        """Make a request to the Subsonic API with proper authentication."""
        auth_params = self._generate_auth_params()
        if params:
            auth_params.update(params)

        response = self.get(f"{self.API_PREFIX}/{endpoint}", params=auth_params)
        response.raise_for_status()

        data = response.json()

        # Check for Subsonic API errors
        subsonic_response = data.get("subsonic-response", {})
        if subsonic_response.get("status") != "ok":
            error = subsonic_response.get("error", {})
            raise Exception(
                f"Subsonic API error: {error.get('message', 'Unknown error')}"
            )

        return subsonic_response

    def validate_connection(self) -> tuple[bool, str]:
        """Validate connection to Navidrome server."""
        try:
            # Test connection with ping endpoint
            result = self._subsonic_request("ping")
            if result.get("status") == "ok":
                return True, "Connection successful"
            return False, "Server did not respond properly"
        except Exception as exc:
            logging.error("Navidrome: connection validation failed – %s", exc)
            return False, f"Connection failed: {exc!s}"

    def libraries(self) -> dict[str, str]:
        """Return mapping of library_id → display_name."""
        try:
            result = self._subsonic_request("getMusicFolders")
            folders = result.get("musicFolders", {}).get("musicFolder", [])

            # Handle single folder response (not in array)
            if isinstance(folders, dict):
                folders = [folders]

            return {str(folder["id"]): folder["name"] for folder in folders}
        except Exception as exc:
            logging.warning("Navidrome: failed to fetch libraries – %s", exc)
            return {}

    def get_recent_items(
        self,
        library_id: str | None = None,  # noqa: ARG002
        limit: int = 6,
        library_names: Collection[str] | None = None,
    ) -> list[dict[str, str]]:
        """Get the newest albums from Navidrome for the wizard widget.

        Args:
            library_id: Unused; libraries are chosen by name.
            limit: Maximum number of items to return
            library_names: Optional library (music folder) names to filter
                by. Case does not matter. ``None`` uses all libraries.

        Returns:
            list: Dicts with 'title', 'year', 'thumb', 'type' and 'added_at'
        """
        if not self.url:
            return []

        try:
            if library_names is None:
                folder_ids: list[str | None] = [None]
            else:
                folder_ids = [
                    folder_id
                    for folder_id, name in self.libraries().items()
                    if library_name_selected(name, library_names)
                ]

            albums: list[dict] = []
            for folder_id in folder_ids:
                params = {"type": "newest", "size": str(limit)}
                if folder_id is not None:
                    params["musicFolderId"] = folder_id
                result = self._subsonic_request("getAlbumList2", params)
                found = (result.get("albumList2") or {}).get("album", [])
                albums.extend([found] if isinstance(found, dict) else found)

            return newest_first([self._recent_item(a) for a in albums], limit)

        except Exception as e:
            logging.warning(f"Failed to get recent items from Navidrome: {e}")
            return []

    def _recent_item(self, album: dict) -> dict[str, str]:
        """Convert one getAlbumList2 album to a recent item."""
        title = album.get("name") or "Unknown"
        if album.get("artist"):
            title = f"{title} \u2013 {album['artist']}"
        thumb = ""
        if album.get("coverArt"):
            # Subsonic only takes credentials as query parameters. They stay
            # inside the opaque image proxy token and never reach the browser.
            params = self._generate_auth_params()
            params.update({"id": album["coverArt"], "size": "300"})
            thumb = self.generate_image_proxy_url(
                f"{self.url}{self.API_PREFIX}/getCoverArt?{urlencode(params)}"
            )
        return {
            "title": title,
            "year": str(album.get("year") or ""),
            "thumb": thumb,
            "type": "album",
            "added_at": album.get("created") or "",
        }

    def scan_libraries(
        self, url: str | None = None, token: str | None = None
    ) -> dict[str, str]:
        """Scan available libraries on this Navidrome server."""
        try:
            if url and token:
                # Create temporary client for scanning
                temp_client = NavidromeClient()
                temp_client.url = url.rstrip("/")
                temp_client.token = token
                return {
                    name: lib_id for lib_id, name in temp_client.libraries().items()
                }
            # Use saved credentials
            return {name: lib_id for lib_id, name in self.libraries().items()}
        except Exception as exc:
            logging.warning("Navidrome: failed to scan libraries – %s", exc)
            return {}

    # Navidrome is matched on the username, which is also the stored token.
    _user_key = "username"

    def _native_login(self) -> str:
        """Log in to the native API and return the token (a JWT).

        Navidrome: ``POST /auth/login`` (server/server.go, server/auth.go).
        """
        if not self.token:
            raise ValueError("API token (password) is required for Navidrome")

        response = self.post(
            "/auth/login",
            json={"username": self.ADMIN_USERNAME, "password": self.token},
            headers={"Content-Type": "application/json"},
        )
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Navidrome login returned an invalid answer")
        token = payload.get("token")
        # Do not put a token with other characters in a header: the error for
        # a bad header value contains the value.
        if not isinstance(token, str) or not self._NATIVE_TOKEN_RE.fullmatch(token):
            raise ValueError("Navidrome login did not return a token")
        # Only an administrator gets the list of all users.
        if payload.get("isAdmin") is not True:
            raise ValueError(
                f"The Navidrome account '{self.ADMIN_USERNAME}' is not an administrator"
            )
        return token

    def _native_users(self, token: str) -> list[dict]:
        """Return all users from the native API, or raise.

        Navidrome: ``GET /api/user`` (server/nativeapi/native_api.go). Without
        the ``_start`` and ``_end`` parameters there is no limit, so one
        answer has all users. ``X-Total-Count`` is the number of users.
        """
        response = self.get(
            "/api/user", headers={"x-nd-authorization": f"Bearer {token}"}
        )
        users = response.json()
        if not isinstance(users, list):
            raise ValueError("Navidrome returned an invalid user list")
        for user in users:
            username = user.get("userName") if isinstance(user, dict) else None
            if not isinstance(username, str) or not username:
                raise ValueError("Navidrome returned an invalid user list")

        total = response.headers.get("X-Total-Count")
        if total is not None and int(total) != len(users):
            raise ValueError(f"Navidrome returned {len(users)} of {int(total)} users")
        return users

    def _fetch_remote_users(self) -> dict[str, dict]:
        """Return all Navidrome users by username, from the native API.

        Do not use the Subsonic ``getUsers`` here, not even when the native
        API fails. Navidrome returns only the calling account for it, and
        ``list_users`` would delete the stored row of each other user.
        """
        secrets_used = [getattr(self, "token", None)]
        try:
            token = self._native_login()
            secrets_used.append(token)
            users_data = self._native_users(token)
        except Exception as exc:
            self._remove_secrets(exc, secrets_used)
            raise

        users: dict[str, dict] = {}
        for native in users_data:
            # The stored rows match by the exact username, so keep its case.
            username = native["userName"]
            if username in users:
                raise ValueError("Navidrome returned a username two times")
            # The hooks below read the field names of the Subsonic API.
            users[username] = {
                "username": username,
                "email": native.get("email") or "",
                "adminRole": native.get("isAdmin") is True,
            }
        return users

    @staticmethod
    def _remove_secrets(exc: BaseException, secrets_used: list) -> None:
        """Remove the password and the token from the text of *exc*."""
        found = [value for value in secrets_used if isinstance(value, str) and value]
        pending: list[BaseException | None] = [exc]
        seen: set[int] = set()
        while pending:
            error = pending.pop()
            if error is None or id(error) in seen:
                continue
            seen.add(id(error))
            args = []
            for arg in error.args:
                text = str(arg)
                for value in found:
                    text = text.replace(value, "***")
                # Keep an argument that has no secret as it is.
                args.append(arg if text == str(arg) else text)
            error.args = tuple(args)
            pending += [error.__cause__, error.__context__]

    def _new_user_row(self, remote_user: dict) -> User:
        return User(
            username=remote_user["username"],
            token=remote_user["username"],  # Use username as token for Navidrome
            email=remote_user.get("email", ""),
            code="empty",
        )

    def _apply_remote_user(
        self,
        user: User,
        remote_user: dict,
        context: Any,  # noqa: ARG002
    ) -> None:
        # Navidrome can have no e-mail for a user. Then keep the stored one.
        user.email = remote_user.get("email") or user.email

        # Use standardized permissions helper for consistency
        permissions = StandardizedPermissions.for_navidrome(remote_user)
        user.allow_downloads = permissions.allow_downloads
        user.allow_live_tv = permissions.allow_live_tv
        user.is_admin = permissions.is_admin

    def create_user(
        self,
        username: str,
        password: str,
        email: str,
        *,
        is_admin: bool = False,
        allow_downloads: bool = True,
    ) -> str:
        """Create a user and return the username (Navidrome uses username as identifier)."""
        try:
            params = {
                "username": username,
                "password": password,
                "email": email,
                "adminRole": "true" if is_admin else "false",
                "downloadRole": "true" if allow_downloads else "false",
                "uploadRole": "false",  # Don't allow uploads by default
                "playlistRole": "true",  # Allow playlist creation
                "coverArtRole": "false",  # Don't allow cover art changes
                "commentRole": "false",  # Don't allow comments
                "podcastRole": "false",  # Don't allow podcast management
                "streamRole": "true",  # Allow streaming
                "jukeboxRole": "false",  # Don't allow jukebox mode
                "shareRole": "false",  # Don't allow sharing
            }

            self._subsonic_request("createUser", params)
            return username
        except Exception as exc:
            logging.error("Navidrome: failed to create user – %s", exc)
            raise

    def update_user(self, username: str, payload: dict[str, Any]):
        """Update user with given parameters."""
        try:
            params = {"username": username}

            # Map common payload fields to Subsonic parameters
            if "password" in payload:
                params["password"] = payload["password"]
            if "email" in payload:
                params["email"] = payload["email"]
            if "is_admin" in payload:
                params["adminRole"] = "true" if payload["is_admin"] else "false"
            if "allow_downloads" in payload:
                params["downloadRole"] = (
                    "true" if payload["allow_downloads"] else "false"
                )

            self._subsonic_request("updateUser", params)
        except Exception as exc:
            logging.error("Navidrome: failed to update user %s – %s", username, exc)
            raise

    def enable_user(self, user_id: str) -> bool:  # noqa: ARG002
        """Enable a user account on Navidrome.

        Args:
            user_id: The user's Navidrome ID (unused - Navidrome doesn't support enable/disable)

        Returns:
            bool: True if the user was successfully enabled, False otherwise
        """
        try:
            # Navidrome doesn't have a direct enable feature
            # Return False to indicate this operation is not supported
            structlog.get_logger().warning(
                "Navidrome does not support enabling users. They need to be given library access."
            )
            return False
        except Exception as e:
            structlog.get_logger().error(f"Failed to enable Navidrome user: {e}")
            return False

    def disable_user(self, user_id: str) -> bool:  # noqa: ARG002
        """Disable a user account on Navidrome.

        Args:
            user_id: The user's Navidrome usernameFailed to disable

        Returns:
            bool: True if the user was successfully disabled, False otherwise
        """
        try:
            # Navidrome doesn't have a disable feature, we can only delete users
            # Return False to indicate this operation is not supported
            structlog.get_logger().warning(
                "Navidrome does not support disabling users, only deletion"
            )
            return False
        except Exception as e:
            structlog.get_logger().error(f"Failed to disable Navidrome user: {e}")
            return False

    def delete_user(self, username: str):
        """Delete a user permanently from Navidrome."""
        try:
            self._subsonic_request("deleteUser", {"username": username})
        except Exception as exc:
            logging.error("Navidrome: failed to delete user %s – %s", username, exc)
            raise

    def get_user(self, username: str):
        """Get user info in legacy format for backward compatibility."""
        details = self.get_user_details(username)
        return {
            "username": details.username,
            "email": details.email,
            "isActive": details.is_enabled,
            "createdAt": int(details.created_at.timestamp() * 1000)
            if details.created_at
            else None,
            "lastSeen": int(details.last_active.timestamp() * 1000)
            if details.last_active
            else None,
            "permissions": {"admin": details.is_admin},
        }

    def get_user_details(self, user_identifier: str | int) -> MediaUserDetails:
        """Get detailed user information in standardized format."""
        username = str(user_identifier)
        from app.services.media.utils import (
            LibraryAccessHelper,
            StandardizedPermissions,
            create_standardized_user_details,
        )

        # Get raw user data from Navidrome API
        result = self._subsonic_request("getUser", {"username": username})
        raw_user = result.get("user", {})

        # Extract standardized permissions using shared utility
        permissions = StandardizedPermissions.for_navidrome(raw_user)

        # Navidrome gives full access to all libraries
        library_access = LibraryAccessHelper.create_full_access()

        return create_standardized_user_details(
            user_id=username,
            username=raw_user.get("username", username),
            email=raw_user.get("email"),
            permissions=permissions,
            library_access=library_access,
            created_at=None,  # Navidrome doesn't expose creation date
            last_active=None,  # Navidrome doesn't expose last seen
            is_enabled=True,  # Navidrome doesn't have disabled users concept
        )

    def _do_join(
        self,
        username: str,
        password: str,
        confirm: str,
        email: str,
        code: str,
    ):
        """Public invite flow for Navidrome users."""
        if not 1 <= len(username) <= 50:
            return False, "Username must be 1-50 characters."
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

        existing = User.query.filter(
            or_(User.username == username, User.email == email),
            User.server_id == server_id,
        ).first()
        if existing:
            return False, "User or e-mail already exists."

        try:
            inv = Invitation.query.filter_by(code=code).first()

            # Get download permission from invitation
            allow_downloads = getattr(inv, "allow_downloads", True)
            if allow_downloads is None:
                allow_downloads = True

            # Create user on Navidrome
            user_id = self.create_user(
                username, password, email=email, allow_downloads=allow_downloads
            )
            if not user_id:
                return False, "Failed to create user on server"

            # Calculate expiry
            from app.services.expiry import calculate_user_expiry

            expires = (
                calculate_user_expiry(inv, getattr(self, "server_id", None))
                if inv
                else None
            )

            # Store locally
            local = User(
                token=user_id,
                username=username,
                email=email,
                code=code,
                expires=expires,
                server_id=server_id,
            )
            db.session.add(local)
            db.session.commit()

            return True, ""

        except Exception as exc:
            logging.error("Navidrome join failed: %s", exc)
            db.session.rollback()
            return False, "Failed to create user"

    def now_playing(self) -> list[dict]:
        """Return active sessions from Navidrome.

        Raises when the session list cannot be fetched or read. Then a caller
        can tell a failed poll from a server with no sessions. Returns [] only
        when the server reports no sessions.
        """
        result = self._subsonic_request("getNowPlaying")
        now_playing_data = result.get("nowPlaying") or {}
        if not isinstance(now_playing_data, dict):
            raise ValueError("Navidrome returned an invalid now playing list")
        entries = now_playing_data.get("entry", [])

        # Handle single entry response (not in array)
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list):
            raise ValueError("Navidrome returned an invalid now playing list")

        active = []
        for entry in entries:
            try:
                session_data = self._now_playing_entry(entry)
            except Exception as exc:
                # One bad entry must not hide the other sessions.
                logging.warning("Navidrome: failed to read a session – %s", exc)
                continue
            active.append(session_data)

        return active

    def _now_playing_entry(self, entry: dict) -> dict:
        """Convert one getNowPlaying entry to a now-playing dict."""
        position_ms, progress, state = self._playback(entry)
        session_data = {
            "user_name": entry.get("username", "Unknown"),
            "media_title": entry.get("title", "Unknown Track"),
            "media_type": "track",
            "progress": progress,
            "state": state,
            "session_id": entry.get("id", ""),
            "client": entry.get("playerName", "Unknown"),
            "device_name": entry.get("playerName", "Unknown Device"),
            "position_ms": position_ms,
            "duration_ms": (entry.get("duration", 0) * 1000)
            if entry.get("duration")
            else 0,
            "artwork_url": f"{self.url}{self.API_PREFIX}/getCoverArt?id={entry.get('coverArt', '')}&"
            + "&".join(f"{k}={v}" for k, v in self._generate_auth_params().items())
            if entry.get("coverArt")
            else None,
            "thumbnail_url": None,
            "transcoding": {"is_transcoding": False, "direct_play": True},
        }

        # Add artist and album info if available
        if entry.get("artist"):
            session_data["artist"] = entry["artist"]
        if entry.get("album"):
            session_data["album"] = entry["album"]

        return session_data

    @staticmethod
    def _playback(entry: dict) -> tuple[int, float, str]:
        """Return (position_ms, progress, state) for one getNowPlaying entry.

        Navidrome 0.65+ reports positionMs and state for players that send
        them (OpenSubsonic playbackReport extension). Without them, treat the
        track as playing from the start, as before.
        """
        position = entry.get("positionMs")
        if not isinstance(position, int | float) or isinstance(position, bool):
            position = 0
        position = max(int(position), 0)
        duration_ms = (entry.get("duration") or 0) * 1000
        progress = min(position / duration_ms, 1.0) if duration_ms else 0.0
        state = str(entry.get("state") or "").lower()
        state = {"starting": "buffering"}.get(state, state)
        if state not in ("playing", "paused", "stopped", "buffering"):
            state = "playing"
        return position, progress, state

    def statistics(self):
        """Return server statistics for Navidrome."""
        try:
            stats = {
                "library_stats": {},
                "user_stats": {},
                "server_stats": {},
                "content_stats": {},
            }

            # Get user count
            try:
                result = self._subsonic_request("getUsers")
                users_data = result.get("users", {}).get("user", [])
                if isinstance(users_data, dict):
                    users_data = [users_data]
                total_users = len(users_data)
            except Exception as exc:
                logging.error("Navidrome statistics: failed to fetch users – %s", exc)
                total_users = 0

            # Get active sessions
            try:
                active_sessions = self.now_playing()
            except Exception as exc:
                logging.error(
                    "Navidrome statistics: failed to calculate active sessions – %s",
                    exc,
                )
                active_sessions = []

            stats["user_stats"] = {
                "total_users": total_users,
                "active_sessions": len(active_sessions),
            }

            stats["server_stats"] = {
                "version": "Unknown",  # Navidrome doesn't expose version in Subsonic API
                "transcoding_sessions": 0,  # Not applicable for music streaming
            }

            return stats

        except Exception as e:
            logging.error(f"Failed to get Navidrome statistics: {e}")
            return {
                "library_stats": {},
                "user_stats": {},
                "server_stats": {},
                "content_stats": {},
                "error": str(e),
            }

    def get_user_count(self) -> int:
        """Get lightweight user count from database without triggering sync."""
        try:
            from app.models import MediaServer, User

            if hasattr(self, "server_id") and self.server_id:
                count = User.query.filter_by(server_id=self.server_id).count()
            else:
                # Fallback for legacy settings: find MediaServer for this server type
                servers = MediaServer.query.filter_by(server_type="navidrome").all()
                if servers:
                    server_ids = [s.id for s in servers]
                    count = User.query.filter(User.server_id.in_(server_ids)).count()
                else:
                    # Ultimate fallback: no easy API for user count in Navidrome
                    count = 0
            return count
        except Exception as e:
            logging.error(f"Failed to get Navidrome user count from database: {e}")
            return 0

    def get_server_info(self) -> dict:
        """Get lightweight server information without triggering user sync."""
        try:
            # Navidrome doesn't have traditional sessions/transcoding
            return {
                "version": "Unknown",  # Would need API call to get version
                "transcoding_sessions": 0,  # Navidrome doesn't transcode
                "active_sessions": 0,  # Would need to implement session tracking
            }
        except Exception as e:
            logging.error(f"Failed to get Navidrome server info: {e}")
            return {
                "version": "Unknown",
                "transcoding_sessions": 0,
                "active_sessions": 0,
            }

    def get_readonly_statistics(self) -> dict:
        """Get lightweight statistics without triggering user synchronization."""
        try:
            user_count = self.get_user_count()
            server_info = self.get_server_info()

            return {
                "user_stats": {
                    "total_users": user_count,
                    "active_sessions": server_info.get("active_sessions", 0),
                },
                "server_stats": {
                    "version": server_info.get("version", "Unknown"),
                    "transcoding_sessions": server_info.get("transcoding_sessions", 0),
                },
                "library_stats": {},
                "content_stats": {},
            }
        except Exception as e:
            logging.error(f"Failed to get Navidrome readonly statistics: {e}")
            return {
                "user_stats": {"total_users": 0, "active_sessions": 0},
                "server_stats": {"version": "Unknown", "transcoding_sessions": 0},
                "library_stats": {},
                "content_stats": {},
                "error": str(e),
            }

    def _headers(self) -> dict[str, str]:
        """Return default headers for requests."""
        return {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        }

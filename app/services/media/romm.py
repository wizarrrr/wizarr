from __future__ import annotations

import base64
import logging
import threading
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.media.user_details import MediaUserDetails

import requests
import structlog
from cachetools import TTLCache

from app.extensions import db
from app.models import Invitation, User
from app.services import outbound
from app.services.invites import is_invite_valid

from .client_base import (
    EMAIL_RE,
    RestApiMixin,
    get_http_session,
    register_media_client,
)

"""Romm media‐server client.

This minimal implementation lets Wizarr recognise RomM as a media‐server
backend so that an admin can store RomM connection credentials, scan the
list of *platforms* (treated as "libraries"), and present basic read‐only
user information in the UI.

NOTE – RomM exposes a comprehensive HTTP API that is documented via
OpenAPI (see /api/docs on any RomM instance).  To keep the initial
integration small we only implement the endpoints that Wizarr currently
needs:

    * GET /api/platforms  –>  list of platforms (= libraries)
    * GET /api/users      –>  list all users (admin only)
    * GET /api/activity   –>  live "currently playing" sessions (RomM 5.0+,
                              needs the ``roms.user.read`` scope)
    * GET /api/heartbeat  –>  server version (no authentication needed)


"""

# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

# Simple e-mail validation (same pattern as other clients)

# User sync: the page size, and the most pages that one sync reads from a
# server that pages its users.
USER_PAGE_SIZE = 100
USER_PAGE_CAP = 1000

# The URLs of the servers without an activity API (RomM before 5.0). Wizarr
# reads the sessions every 30 seconds, and again for the dashboard, so it does
# not ask such a server again for this time. Then it sees an update of RomM.
# TTLCache is not thread-safe: the lock guards each read and write.
_ACTIVITY_API_RETRY = 3600  # seconds
_no_activity_api: TTLCache = TTLCache(maxsize=32, ttl=_ACTIVITY_API_RETRY)
_no_activity_api_lock = threading.Lock()


def forget_missing_activity_api() -> None:
    """Ask each server for its sessions again. For a server edit or delete."""
    with _no_activity_api_lock:
        _no_activity_api.clear()


@register_media_client("romm")
class RommClient(RestApiMixin):
    """Very small wrapper around the RomM REST API."""

    @classmethod
    def check_connection(cls, url: str, token: str) -> tuple[bool, str]:
        from app.services.servers import check_romm

        return check_romm(url, token)

    API_PREFIX = "/api"

    def __init__(self, *args, **kwargs):
        # Defaults for historical callers
        kwargs.setdefault("url_key", "server_url")
        kwargs.setdefault("token_key", "api_key")
        super().__init__(*args, **kwargs)

    def _headers(self) -> dict[str, str]:  # type: ignore
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Basic {self.token}"
        return headers

    # ------------------------------------------------------------------
    # Wizarr API – libraries
    # ------------------------------------------------------------------

    def libraries(self) -> dict[str, str]:
        """Return mapping of platform_id → display_name."""
        try:
            response = self.get(f"{self.API_PREFIX}/platforms")
            data: list[dict[str, Any]] = response.json()
            return {p["id"]: p.get("name", p["id"]) for p in data}
        except Exception as exc:
            logging.warning("RomM: failed to fetch platforms – %s", exc)
            return {}

    def scan_libraries(
        self, url: str | None = None, token: str | None = None
    ) -> dict[str, str]:
        """Scan available platforms on this RomM server.

        Args:
            url: Optional server URL override
            token: Optional API token override

        Returns:
            dict: Platform name -> platform ID mapping
        """
        try:
            if url and token:
                # RomM uses basic auth with token as password
                auth_header = base64.b64encode(f"admin:{token}".encode()).decode()
                headers = {"Authorization": f"Basic {auth_header}"}
                response = get_http_session().get(
                    f"{url.rstrip('/')}/api/platforms", headers=headers, timeout=10
                )
                response.raise_for_status()
                data = response.json()
            else:
                # Use saved credentials
                response = self.get(f"{self.API_PREFIX}/platforms")
                data = response.json()

            return {p.get("name", p["id"]): p["id"] for p in data}
        except Exception as e:
            logging.warning("RomM: failed to scan platforms – %s", e)
            return {}

    # ------------------------------------------------------------------
    # Wizarr API – users (read-only)
    # ------------------------------------------------------------------

    def _fetch_remote_users(self) -> dict[str, Any]:
        """Return the RomM users by id.

        Requires the supplied API token to belong to a RomM *admin* user as
        `/api/users` is admin-only.
        """
        # RomM returns all users as one list. The endpoint has no paging
        # parameters (RomM 3.0.0 to 5.5.2), so one request is the full list.
        path = f"{self.API_PREFIX}/users"
        payload = self.get(path).json()
        if isinstance(payload, list):
            return self._users_by_id(payload)

        # Not a list. The paged RomM endpoints answer with
        # {"items", "total", "limit", "offset"}: read that form too, in case
        # a later RomM pages its users. Each check below raises, because
        # list_users deletes the stored users that are not in the result.
        users: dict[str, Any] = {}
        offset, asked, pages = 0, None, 1
        while True:
            items = payload.get("items") if isinstance(payload, dict) else None
            total = payload.get("total") if isinstance(payload, dict) else None
            if (
                not isinstance(items, list)
                or not isinstance(total, int)
                or isinstance(total, bool)
            ):
                raise ValueError(
                    f"RomM: unexpected /users payload at offset={offset}: "
                    f"{payload!r:.200}"
                )
            if asked is not None and len(items) > asked:
                raise ValueError(
                    f"RomM: /users returned {len(items)} users at offset={offset}, "
                    f"more than the {asked} asked for"
                )

            page = self._users_by_id(items)
            if not users.keys().isdisjoint(page):
                raise ValueError(
                    f"RomM: /users repeated users at offset={offset}; "
                    "the server ignores the paging parameters"
                )
            users.update(page)
            offset += len(items)

            if len(users) >= total:
                return users
            if not items:
                raise ValueError(
                    f"RomM: /users ended after {len(users)} of {total} users"
                )
            if pages >= USER_PAGE_CAP:
                raise ValueError(
                    f"RomM: /users has more than {USER_PAGE_CAP} pages "
                    f"({len(users)} of {total} users read)"
                )

            pages += 1
            asked = USER_PAGE_SIZE
            payload = self.get(path, params={"offset": offset, "limit": asked}).json()

    @staticmethod
    def _users_by_id(remote_users: list[dict[str, Any]]) -> dict[str, Any]:
        return {str(u.get("id") or u["username"]): u for u in remote_users}

    def _new_user_row(self, remote_user: dict[str, Any]) -> User:
        return User(
            username=remote_user.get("username", "romm-user"),
            email=remote_user.get("email", ""),
            code="romm",  # placeholder – no invite code
            # No password: User has no password column.
        )

    def _apply_remote_user(
        self,
        user: User,
        remote_user: dict[str, Any],
        context: Any,  # noqa: ARG002
    ) -> None:
        user.username = remote_user.get("username", user.username)
        user.email = remote_user.get("email", user.email)

        # RomM doesn't have specific download/live TV policies
        user.allow_downloads = True  # Default for gaming apps
        user.allow_live_tv = False  # RomM doesn't have Live TV
        user.is_admin = False  # Would need API call to determine

    # ------------------------------------------------------------------
    # Un-implemented mutating operations
    # ------------------------------------------------------------------

    # Even though Wizarr currently doesn't expose UI to mutate RomM users, we
    # provide simple wrappers so future work (or API consumers) can call them.

    def create_user(
        self, username: str, password: str, email: str | None = None
    ) -> str:
        """Create a RomM user and return the new ``user_id``.

        Only *username* and *password* are mandatory according to RomM docs.
        """
        payload: dict[str, Any] = {
            "username": username,
            "password": password,
            "email": email,
            "role": "VIEWER",
        }

        # ------------------------------------------------------------------
        # Attempt 1 – query-string parameters (matches observed RomM behaviour)
        # ------------------------------------------------------------------
        try:
            r = self.post(f"{self.API_PREFIX}/users", params=payload)
        except requests.HTTPError as exc:
            r = exc.response  # type: ignore

        # If the server expects JSON body instead, fall back once
        if r is not None and r.status_code == 422:
            try:
                logging.warning(
                    "ROMM create_user validation error (params): %s", r.json()
                )
            except Exception:
                logging.warning(
                    "ROMM create_user validation 422 (params) with non-JSON body: %s",
                    r.text,
                )

            alt = payload.copy()
            alt["passwordConfirm"] = password  # older builds require this field

            try:
                r = self.post(f"{self.API_PREFIX}/users", json=alt)
            except requests.HTTPError as exc:
                r = exc.response  # type: ignore

        data: dict[str, Any] = {}
        try:
            if r is not None:
                data = r.json()
        except Exception as exc:
            logging.debug(f"Failed to parse RomM user creation response: {exc}")

        return data.get("id") or data.get("user", {}).get("id")  # type: ignore

    def update_user(self, user_id: str, fields: dict[str, str]) -> dict[str, Any]:
        """Change the given fields of a RomM account, and return the account.

        RomM has only a PUT route for this. RomM 3 reads the fields from the
        query, and RomM 4 and later from the form. Each of them ignores the
        other place, and answers 200. So the request has the fields in both.
        A field that is not in the request stays as it is.
        Do not send a password here: a query can be in the log of a proxy.
        """
        path = f"{self.API_PREFIX}/users/{user_id}"
        return self.put(path, params=fields, data=fields).json()

    def enable_user(self, user_id: str) -> bool:
        """Enable a user account on RomM.

        Args:
            user_id: The user's RomM ID

        Returns:
            bool: True if the user was successfully enabled, False otherwise
        """
        try:
            account = self.update_user(user_id, {"enabled": "true"})
            return self._confirms_state(account, user_id, "enabled", True)
        except Exception as e:
            structlog.get_logger().error(f"Failed to enable RomM user: {e}")
            return False

    def disable_user(self, user_id: str) -> bool:
        """Disable a user account on RomM.

        Args:
            user_id: The user's RomM ID

        Returns:
            bool: True if the user was successfully disabled, False otherwise
        """
        try:
            account = self.update_user(user_id, {"enabled": "false"})
            return self._confirms_state(account, user_id, "enabled", False)
        except Exception as e:
            structlog.get_logger().error(f"Failed to disable RomM user: {e}")
            return False

    def delete_user(self, user_id: str) -> None:
        self._delete_account(f"{self.API_PREFIX}/users/{user_id}", user_id)

    def _is_administrator(self, account: dict[str, Any]) -> bool:
        # "admin" in RomM 3 and later, "ADMIN" in some answers.
        return str(account.get("role")).lower() == "admin"

    def get_user(self, user_id: str) -> dict[str, Any]:
        """Get user info in legacy format for backward compatibility."""
        details = self.get_user_details(user_id)
        return {
            "id": details.user_id,
            "username": details.username,
            "email": details.email,
            "role": "ADMIN" if details.is_admin else "VIEWER",
            "enabled": details.is_enabled,
            "created_at": details.created_at.isoformat() + "Z"
            if details.created_at
            else None,
        }

    def get_user_details(self, user_identifier: str | int) -> MediaUserDetails:
        """Get detailed user information in standardized format."""
        user_id = str(user_identifier)
        from app.services.media.utils import (
            DateHelper,
            LibraryAccessHelper,
            StandardizedPermissions,
            create_standardized_user_details,
        )

        # Get raw user data from RomM API
        r = self.get(f"{self.API_PREFIX}/users/{user_id}")
        raw_user = r.json()

        # Extract permissions using utility
        permissions = StandardizedPermissions.for_basic_server(
            "romm",
            is_admin=raw_user.get("role") == "ADMIN",
            allow_downloads=True,  # ROM files can be downloaded
        )

        # RomM gives full access to all libraries
        library_access = LibraryAccessHelper.create_full_access()

        # Parse creation date
        created_at = DateHelper.parse_iso_date(raw_user.get("created_at"))

        return create_standardized_user_details(
            user_id=str(raw_user.get("id", user_id)),
            username=raw_user.get("username", "Unknown"),
            email=raw_user.get("email"),
            permissions=permissions,
            library_access=library_access,
            created_at=created_at,
            last_active=None,  # RomM doesn't track last active time
            is_enabled=raw_user.get("enabled", True),
        )

    # ------------------------------------------------------------------
    # Public sign-up via invites (same contract as other clients)
    # ------------------------------------------------------------------

    def _password_for_db(self, password: str) -> str:
        """Return value stored in local DB for the given raw password."""
        return password  # no hashing for now – keep consistent with other svc

    def now_playing(self) -> list[dict]:
        """Return the active play sessions on this RomM server.

        RomM 5.0+ keeps "currently playing" state in Redis (90 s TTL, refreshed
        by client heartbeats) and lists it at ``GET /api/activity``. The call
        needs the ``roms.user.read`` scope. RomM leaves out the sessions of
        ROMs that the configured account cannot see; an admin sees them all.

        Raises on HTTP, connection and timeout errors, when the body is not
        valid JSON, and (``ValueError``) when it is not a list. Then a caller
        can tell a failed poll from a server with no sessions. Entries that
        cannot be read are skipped. Returns [] when the server reports no
        sessions, or when RomM itself answers 404 because it is older than
        5.0 and has no activity API. Such a server is not asked again for
        ``_ACTIVITY_API_RETRY`` seconds.
        """
        with _no_activity_api_lock:
            if self.url in _no_activity_api:
                return []
        try:
            response = self.get(
                f"{self.API_PREFIX}/activity", expected_error=self._is_missing_route
            )
        except requests.HTTPError as exc:
            if not self._is_missing_route(exc.response):
                raise
            self._remember_missing_activity_api()
            return []

        entries = response.json()
        if not isinstance(entries, list):
            raise ValueError("RomM returned an invalid session list")

        sessions = []
        for entry in entries:
            try:
                sessions.append(self._now_playing_entry(entry))
            except Exception as exc:
                # One bad entry must not hide the other sessions.
                logging.warning("RomM: failed to read a session – %s", exc)
        return sessions

    def _remember_missing_activity_api(self) -> None:
        with _no_activity_api_lock:
            # Two polls at the same time write one line.
            is_known = self.url in _no_activity_api
            _no_activity_api[self.url] = True
        if not is_known:
            logging.warning(
                "RomM at %s shows no active sessions: it has no /api/activity, "
                "which needs RomM 5.0 or later. Wizarr asks again in %d minutes.",
                outbound.redact_urls(self.url or ""),
                _ACTIVITY_API_RETRY // 60,
            )

    @staticmethod
    def _is_missing_route(response: requests.Response | None) -> bool:
        """Whether RomM itself answered 404 because it has no such route.

        FastAPI answers an unknown route with ``{"detail": "Not Found"}``. A
        reverse proxy in front of a stopped RomM can also answer 404, with
        another body. That is a failed poll, not a server without the API.
        """
        if response is None or response.status_code != 404:
            return False
        try:
            body = response.json()
        except ValueError:
            return False
        return isinstance(body, dict) and body.get("detail") == "Not Found"

    def _now_playing_entry(self, entry: dict) -> dict:
        """Convert one ``/api/activity`` entry to a now-playing dict.

        RomM keys activity by ``user_id:device_id`` and keeps that key when the
        player switches games on the same device. The session id adds the
        ``rom_id``, so a switch ends one session and starts another instead of
        renaming the running session to the new game.

        Raises:
            ValueError: if the entry has no ``user_id``, ``device_id`` or
                ``rom_id``. Without them the session cannot be tracked.
        """
        user_id = entry.get("user_id")
        device_id = entry.get("device_id")
        rom_id = entry.get("rom_id")
        if user_id is None or not device_id or rom_id is None:
            raise ValueError("activity entry has no user_id, device_id or rom_id")

        return {
            # Required fields
            "user_name": entry.get("username", "Unknown"),
            "media_title": entry.get("rom_name", "Unknown"),
            "session_id": f"{user_id}:{device_id}:{rom_id}",
            # User info
            "user_id": user_id,
            # Media info
            "media_type": "game",
            "media_id": rom_id,
            # Playback info (RomM has no pause/progress/duration)
            "state": "playing",
            "progress": 0.0,
            "transcoding_info": {
                "is_transcoding": False,
                "direct_play": True,
                "video_codec": None,
                "audio_codec": None,
                "container": None,
                "video_resolution": None,
                "transcoding_speed": None,
            },
            # Device info (RomM has a single device_type, no separate device name)
            "client": entry.get("device_type", ""),
            "device_name": "",
            "platform": entry.get("platform_name", ""),
            "artwork_url": self._cover_url(entry),
            # Metadata
            "metadata": {
                "romm_platform_slug": entry.get("platform_slug", ""),
                "romm_device_id": device_id,
                "romm_started_at": entry.get("started_at"),
                "romm_screenshot_path": entry.get("screenshot_path", ""),
            },
        }

    def _cover_url(self, entry: dict) -> str:
        """Build the absolute cover-art URL for a RomM activity entry.

        RomM returns ``rom_cover_path`` as a relative path (e.g.
        ``roms/nes/mario/cover.jpg``) served under ``/assets/romm/resources``.
        We reconstruct the absolute URL and return it *raw*; the now-playing
        card route wraps it in an image-proxy token (see
        ``admin.now_playing_cards``), so proxying here would double-wrap it.
        """
        cover_path = entry.get("rom_cover_path")
        if not cover_path or not self.url:
            return ""
        return f"{self.url.rstrip('/')}/assets/romm/resources/{cover_path.lstrip('/')}"

    def statistics(self):
        """Return essential RomM server statistics for the dashboard.

        Only collects data actually used by the UI:
        - Server version for health card (from /api/heartbeat)
        - Active sessions count for health card (from /api/activity)
        - Transcoding sessions count for health card (always 0 for RomM)
        - Total users count for health card

        Returns:
            dict: Server statistics with minimal API calls
        """
        try:
            stats = {
                "library_stats": {},
                "user_stats": {},
                "server_stats": {},
                "content_stats": {},
            }

            # User statistics - only what's displayed in UI
            try:
                users_response = self.get(f"{self.API_PREFIX}/users").json()
                stats["user_stats"] = {"total_users": len(users_response)}
            except Exception as e:
                logging.error(f"Failed to get RomM user stats: {e}")
                stats["user_stats"] = {"total_users": 0}
            stats["user_stats"]["active_sessions"] = self._active_session_count()

            # Server statistics - minimal data
            try:
                stats["server_stats"] = {
                    "version": self._server_version(),
                    "transcoding_sessions": 0,  # RomM doesn't transcode
                }
            except Exception as e:
                logging.error(f"Failed to get RomM server stats: {e}")
                stats["server_stats"] = {}

            return stats

        except Exception as e:
            logging.error(f"Failed to get RomM statistics: {e}")
            return {
                "library_stats": {},
                "user_stats": {},
                "server_stats": {},
                "content_stats": {},
                "error": str(e),
            }

    def _do_join(
        self,
        username: str,
        password: str,
        confirm: str,
        email: str,
        code: str,
    ) -> tuple[bool, str]:
        """Handle public sign-up via invite for RomM servers."""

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

        try:
            # 1) create remotely – RomM returns the new user ID
            user_id = self.create_user(username, password, email=email)

            # 2) Determine which libraries (platforms) this invite grants
            inv = Invitation.query.filter_by(code=code).first()

            # Currently RomM doesn't expose per-platform permissions in API
            # (viewers can see everything).  We therefore don't attempt to
            # filter library access yet – we only need the DB linkage.

            from app.services.expiry import calculate_user_expiry

            expires = (
                calculate_user_expiry(inv, getattr(self, "server_id", None))
                if inv
                else None
            )

            self._create_user_with_identity_linking(
                {
                    "username": username,
                    "email": email,
                    "token": user_id,
                    "code": code,
                    "expires": expires,
                    "server_id": getattr(self, "server_id", None),
                }
            )
            db.session.commit()

            return True, ""

        except Exception:
            logging.error("ROMM join error", exc_info=True)
            db.session.rollback()
            return False, "An unexpected error occurred."

    def get_user_count(self) -> int:
        """Get lightweight user count from database without triggering sync."""
        try:
            from app.models import MediaServer, User

            if hasattr(self, "server_id") and self.server_id:
                count = User.query.filter_by(server_id=self.server_id).count()
            else:
                # Fallback for legacy settings: find MediaServer for this server type
                servers = MediaServer.query.filter_by(server_type="romm").all()
                if servers:
                    server_ids = [s.id for s in servers]
                    count = User.query.filter(User.server_id.in_(server_ids)).count()
                else:
                    # Ultimate fallback: no easy API for user count in RomM
                    count = 0
            return count
        except Exception as e:
            logging.error(f"Failed to get RomM user count from database: {e}")
            return 0

    def _server_version(self) -> str:
        """Return the RomM version from the unauthenticated ``/api/heartbeat``.

        Returns ``"Unknown"`` when the version cannot be read. Never raises.
        """
        try:
            data = self.get(f"{self.API_PREFIX}/heartbeat").json()
            return str(data["SYSTEM"]["VERSION"])
        except Exception as exc:
            logging.debug("RomM: failed to read the version from heartbeat – %s", exc)
            return "Unknown"

    def _active_session_count(self) -> int:
        """Return the number of active sessions, or 0 when they cannot be read."""
        try:
            return len(self.now_playing())
        except Exception as exc:
            logging.warning("RomM: failed to count active sessions – %s", exc)
            return 0

    def get_server_info(self) -> dict:
        """Get lightweight server information without triggering user sync."""
        try:
            return {
                "version": self._server_version(),
                "transcoding_sessions": 0,  # RomM doesn't transcode
                "active_sessions": self._active_session_count(),
            }
        except Exception as e:
            logging.error(f"Failed to get RomM server info: {e}")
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
            logging.error(f"Failed to get RomM readonly statistics: {e}")
            return {
                "user_stats": {"total_users": 0, "active_sessions": 0},
                "server_stats": {"version": "Unknown", "transcoding_sessions": 0},
                "library_stats": {},
                "content_stats": {},
                "error": str(e),
            }

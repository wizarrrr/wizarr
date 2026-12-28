import datetime
import logging
import re
import threading
from collections.abc import Collection
from contextlib import suppress
from typing import TYPE_CHECKING, Any

import requests
import structlog
from cachetools import TTLCache
from plexapi import TIMEOUT as PLEXAPI_TIMEOUT
from plexapi.exceptions import BadRequest, NotFound, Unauthorized
from plexapi.myplex import MyPlexAccount
from plexapi.server import PlexServer

from app.extensions import db
from app.models import Invitation, Library, MediaServer, User
from app.services.media.service import get_client_for_media_server
from app.services.notifications import notify
from app.services.plex_restrictions import PlexRestrictions

from .client_base import MediaClient, get_http_session, register_media_client
from .plex_custom import accept_invite_v2, update_shared_server
from .utils import enabled_library_names, library_name_selected, newest_first

if TYPE_CHECKING:
    from app.services.media.user_details import MediaUserDetails


# Patch PlexAPI's acceptInvite method with our custom v2 implementation
MyPlexAccount.acceptInvite = accept_invite_v2  # type: ignore


# ─── Shared Plex connections ───────────────────────────────────────────────
#
# The app makes a new PlexClient for each request and each poll. PlexServer()
# sends GET / and MyPlexAccount() signs in to plex.tv in their constructors, so
# we keep the connected objects here and use them again.
#
# Thread safety: gunicorn threads and the activity monitor threads use these
# caches at the same time. TTLCache is not thread-safe, so one lock guards each
# read and write of the caches. We do not hold the lock during network calls.
# Thus two threads can connect for the same key at the same time. The last
# object stays in the cache and the other is discarded, which is harmless. The
# plexapi objects send all requests through the shared requests.Session, and
# its urllib3 pool is thread-safe.

# (connect, read) timeout in seconds. The short connect timeout makes an
# offline server fail in seconds. The read timeout stays at the plexapi default.
_PLEX_TIMEOUT = (5, PLEXAPI_TIMEOUT)
_CONNECTION_TTL = 600
_USER_LIST_TTL = 60
# A server edit changes the URL or token, and thus the cache key. The size
# limit and the TTL remove the old entries.
_CACHE_MAX_ENTRIES = 32

# One warning for each process when plex.tv has no invite endpoint any more.
_invites_endpoint_gone_logged = False

_TRANSPORT_ERRORS = (
    requests.exceptions.RequestException,
    ConnectionError,
    TimeoutError,
)

_plex_cache_lock = threading.Lock()
_plex_servers: TTLCache = TTLCache(maxsize=_CACHE_MAX_ENTRIES, ttl=_CONNECTION_TTL)
_plex_accounts: TTLCache = TTLCache(maxsize=_CACHE_MAX_ENTRIES, ttl=_CONNECTION_TTL)
_plex_user_lists: TTLCache = TTLCache(maxsize=_CACHE_MAX_ENTRIES, ttl=_USER_LIST_TTL)


def _get_plex_server(url: str | None, token: str | None) -> PlexServer:
    """Return a connected PlexServer for (url, token). Use the cache if possible."""
    key = (url, token)
    with _plex_cache_lock:
        server = _plex_servers.get(key)
    if server is not None:
        return server

    # Connect outside the lock. A failure raises here, so it is never cached.
    server = PlexServer(url, token, session=get_http_session(), timeout=_PLEX_TIMEOUT)
    with _plex_cache_lock:
        _plex_servers[key] = server
    return server


def _get_plex_account(token: str | None) -> MyPlexAccount:
    """Return a signed-in MyPlexAccount for the token. Use the cache if possible."""
    with _plex_cache_lock:
        account = _plex_accounts.get(token)
    if account is not None:
        return account

    account = MyPlexAccount(
        token=token, session=get_http_session(), timeout=_PLEX_TIMEOUT
    )
    with _plex_cache_lock:
        _plex_accounts[token] = account
    return account


def _forget_plex_server(url: str | None, token: str | None) -> None:
    with _plex_cache_lock:
        _plex_servers.pop((url, token), None)


def _forget_plex_account(token: str | None) -> None:
    with _plex_cache_lock:
        _plex_accounts.pop(token, None)


def _drop_cached_plex_data(plex_object) -> None:
    """Remove the data that plexapi keeps on a shared object.

    For example, PlexServer.library keeps the library sections. Each new
    PlexClient must see current sections, as it did before we shared the
    object. dict.pop is atomic, so other threads can use the object meanwhile.
    """
    for name in getattr(type(plex_object), "_cached_data_properties", ()):
        plex_object.__dict__.pop(name, None)


def _get_cached_plex_users(token: str | None) -> list | None:
    if not token:
        return None
    with _plex_cache_lock:
        return _plex_user_lists.get(token)


def _store_plex_users(token: str | None, users: list) -> None:
    if not token:
        return
    with _plex_cache_lock:
        _plex_user_lists[token] = list(users)


def _forget_plex_users(token: str | None) -> None:
    if not token:
        return
    with _plex_cache_lock:
        _plex_user_lists.pop(token, None)


def _remove_from_cached_plex_users(token: str | None, plex_user) -> None:
    """Remove one deleted user from the cached list. Keep the other users."""
    if not token:
        return
    with _plex_cache_lock:
        users = _plex_user_lists.get(token)
        if users is not None:
            _plex_user_lists[token] = [u for u in users if u is not plex_user]


def _match_plex_user(users, identifier: str):
    """Find a user with the same rules as MyPlexAccount.user() in plexapi."""
    needle = str(identifier).lower()
    for user in users:
        # Home users do not have an email or a username.
        if needle == (getattr(user, "title", "") or "").lower():
            return user
        username = getattr(user, "username", None)
        email = getattr(user, "email", None)
        user_id = getattr(user, "id", None)
        if (
            username
            and email
            and user_id
            and needle in (username.lower(), email.lower(), str(user_id))
        ):
            return user
    return None


def clear_plex_connection_cache() -> None:
    """Forget all shared Plex connections and user lists.

    Call this after a server edit or delete to free the old entries at once.
    Without a call, the TTL removes them.
    """
    with _plex_cache_lock:
        _plex_servers.clear()
        _plex_accounts.clear()
        _plex_user_lists.clear()


def extract_plex_error_message(exception) -> str:
    """
    Extract human-readable error message from Plex API exceptions.

    Args:
        exception: Exception from plexapi

    Returns:
        Human-readable error message
    """
    error_message = str(exception)

    # Look for XML response with status attribute in the error message
    # Format: plexapi.exceptions.BadRequest: (400) bad_request; https://... <Response code="400" status="Error message"/>
    xml_pattern = r'<Response[^>]+status="([^"]*)"[^>]*/?>'
    xml_match = re.search(xml_pattern, error_message)
    if xml_match:
        return xml_match.group(1)

    # Look for JSON response patterns if XML doesn't work
    # This handles cases where Plex returns JSON errors
    json_pattern = r'"message":\s*"([^"]*)"'
    json_match = re.search(json_pattern, error_message)
    if json_match:
        return json_match.group(1)

    # Look for simple status messages in parentheses
    # Format: (400) some_error_message; ...
    status_pattern = r"\(\d+\)\s+([^;]+);"
    status_match = re.search(status_pattern, error_message)
    if status_match:
        error_text = status_match.group(1).strip()
        # Convert snake_case to readable text
        return error_text.replace("_", " ").title()

    # Fallback to the original exception message but clean it up
    if hasattr(exception, "message"):
        return str(exception.message)

    # Last resort: return a cleaned up version of the exception string
    clean_message = (
        error_message.split(";")[0] if ";" in error_message else error_message
    )
    clean_message = clean_message.replace("plexapi.exceptions.", "").replace(
        "BadRequest: ", ""
    )

    # Check if error is just a library/user ID (strip quotes first)
    stripped = clean_message.strip().strip("'\"")
    if stripped.isdigit():
        return f"Invalid library ID '{stripped}'. Check invitation library settings."

    return clean_message


class PlexInvitationError(Exception):
    """Custom exception for Plex invitation errors with user-friendly messages."""

    def __init__(self, message: str, original_exception=None):
        self.message = message
        self.original_exception = original_exception
        super().__init__(message)


@register_media_client("plex")
class PlexClient(MediaClient):
    """Wrapper that connects to Plex using admin credentials."""

    @classmethod
    def check_connection(cls, url: str, token: str) -> tuple[bool, str]:
        from app.services.servers import check_plex

        return check_plex(url, token)

    def __init__(self, *args, **kwargs):
        if "url_key" not in kwargs:
            kwargs["url_key"] = "server_url"
        if "token_key" not in kwargs:
            kwargs["token_key"] = "api_key"  # noqa: S105  # Parameter name, not actual password

        super().__init__(*args, **kwargs)
        self._server = None
        self._admin = None
        self._server_error: Exception | None = None
        self._admin_error: Exception | None = None

    @property
    def server(self) -> PlexServer:
        if self._server is None:
            # Try to connect one time for each client. Before, each access
            # after a failure connected again and waited for the full timeout.
            if self._server_error is not None:
                raise self._server_error
            try:
                server = _get_plex_server(self.url, self.token)
            except Exception as exc:
                self._server_error = exc
                raise
            _drop_cached_plex_data(server)
            self._server = server
        return self._server

    @property
    def admin(self) -> MyPlexAccount:
        if self._admin is None:
            if self._admin_error is not None:
                raise self._admin_error
            try:
                self._admin = _get_plex_account(self.token)
            except Exception as e:
                logging.error(f"Failed to connect to Plex MyPlexAccount: {e}")
                self._admin_error = ConnectionError(
                    f"Unable to connect to Plex servers: {e}"
                )
                raise self._admin_error from e
        return self._admin

    def _forget_server_on_error(self, exc: BaseException) -> None:
        """Remove the shared server connection after a transport error."""
        if isinstance(exc, (*_TRANSPORT_ERRORS, Unauthorized)):
            _forget_plex_server(self.url, self.token)

    def _forget_admin_on_error(self, exc: BaseException) -> None:
        """Remove the shared plex.tv account after a transport error."""
        if isinstance(exc, (*_TRANSPORT_ERRORS, Unauthorized)):
            _forget_plex_account(self.token)

    def _find_plex_user(self, identifier: str):
        """Find a Plex friend or home user by email, username, title or ID.

        A short-lived cache keeps the user list, so a batch of deletes
        downloads the list one time. If the cached list does not have the
        user, download the list again one time, because the user can be newer
        than the list. Return None if Plex does not have the user.
        """
        token = getattr(self, "token", None)
        cached_users = _get_cached_plex_users(token)
        if cached_users is not None:
            match = _match_plex_user(cached_users, identifier)
            if match is not None:
                return match

        users = self.admin.users()
        _store_plex_users(token, users)
        return _match_plex_user(users, identifier)

    def libraries(self) -> dict[str, str]:
        """Get all libraries with their global IDs.

        Returns:
            dict: Mapping of {global_id: library_name} for database storage
                  where global_id is used as external_id in the Library model
        """
        # Get global library IDs from Plex API
        library_map = self._get_all_library_global_ids()

        # Return {global_id: name} so external_id stores the global ID
        return {str(global_id): name for name, global_id in library_map.items()}

    def libraries_scan_authoritative(self, scan_result: dict[str, str]) -> bool:
        """Cross-check the global-id lookup's count against the local server.

        `libraries()` gets its global section IDs from `plex.tv/api/v2/servers`,
        an account-level endpoint that can transiently return a partial or empty
        `librarySections` list from a perfectly healthy server without raising.
        The local server's own `library.sections()` talks to the Plex Media
        Server directly and isn't subject to that flakiness, so it's a genuine
        second source rather than a guess based on what we already have on file.
        A count mismatch means the global-id result can't be trusted to tell us
        a library was actually removed.
        """
        try:
            true_count = len(self.server.library.sections())
        except Exception:
            return False
        return len(scan_result) == true_count

    # ─── Helper Methods ────────────────────────────────────────────────────────

    def _extract_plex_permissions(self, plex_user) -> dict[str, bool]:
        """Extract all permissions from a Plex user object."""
        return {
            "is_admin": getattr(plex_user, "admin", False),
            "allow_downloads": getattr(plex_user, "allowSync", False),
            "allow_live_tv": getattr(plex_user, "allowChannels", False),
            "allow_camera_upload": getattr(plex_user, "allowCameraUpload", False),
        }

    def _filter_users_for_server(self, admin_users, server_id: str) -> dict[str, Any]:
        """Filter Plex users who have access to this specific server."""
        users_by_email = {}
        for plex_user in admin_users:
            email = getattr(plex_user, "email", None)
            servers = getattr(plex_user, "servers", []) or []

            if email and any(s.machineIdentifier == server_id for s in servers):
                users_by_email[email] = plex_user

        return users_by_email

    def _sync_user_permissions(
        self,
        user: User,
        plex_user,
        library_access: dict[Any, tuple[bool, list[str]]] | None = None,
    ) -> None:
        """Sync permissions and library access from Plex to database user.

        This method makes no network call. ``library_access`` comes from
        ``_get_library_access_by_user``. If it is None, the library access of
        restricted users stays as it is.
        """
        # Update basic info
        user.username = getattr(plex_user, "title", user.username)
        user.photo = getattr(plex_user, "thumb", None)

        # Update permissions
        permissions = self._extract_plex_permissions(plex_user)
        user.is_admin = permissions["is_admin"]
        user.allow_downloads = permissions["allow_downloads"]
        user.allow_live_tv = permissions["allow_live_tv"]
        user.allow_camera_upload = permissions["allow_camera_upload"]

        # Update library access
        access = self._get_user_library_access(plex_user, library_access)
        if access is None:
            return
        library_names, has_full_access = access
        if has_full_access:
            user.set_accessible_libraries(None)
        else:
            user.set_accessible_libraries(library_names or [])

    # ─── Library Access Methods ────────────────────────────────────────────────

    def _get_user_library_access(
        self,
        plex_user,
        library_access: dict[Any, tuple[bool, list[str]]] | None,
    ) -> tuple[list[str] | None, bool] | None:
        """Extract library access: (library_names | None, has_full_access).

        Return None when the library list of a restricted user is not known.
        The caller then keeps the current access.
        """
        # Find this server's share
        matching_share = next(
            (
                s
                for s in getattr(plex_user, "servers", []) or []
                if getattr(s, "machineIdentifier", None)
                == self.server.machineIdentifier
            ),
            None,
        )

        if not matching_share:
            logging.warning(
                f"PLEX: No server share found for user {getattr(plex_user, 'email', 'unknown')}"
            )
            return [], False

        # Check if user has full access
        if getattr(matching_share, "allLibraries", False):
            return None, True

        if library_access is None:
            return None

        entry = library_access.get(getattr(plex_user, "id", None))
        if entry is None:
            email = getattr(plex_user, "email", None)
            entry = library_access.get(email.lower()) if email else None
        if entry is None:
            logging.debug(
                "PLEX: No accepted share for %s; keep current library access",
                getattr(plex_user, "email", "unknown"),
            )
            return None

        all_libraries, library_names = entry
        if all_libraries:
            return None, True
        return library_names, False

    def _get_library_access_by_user(
        self, machine_id: str
    ) -> dict[Any, tuple[bool, list[str]]] | None:
        """Get the library access of all users on this server with one call.

        Before, each restricted user cost one plex.tv call. The map has two
        keys for each share: the Plex user ID (int) and the lowercase email
        or username (str). Each value is (all_libraries, library titles).
        Return None if the call fails.
        """
        try:
            shares = self._fetch_owned_shares()
        except Exception as exc:
            logging.warning(
                "PLEX: Could not get the library shares; keep current library access: %s",
                exc,
            )
            self.remote_errors += 1
            self._forget_admin_on_error(exc)
            return None

        access: dict[Any, tuple[bool, list[str]]] = {}
        for share in shares or []:
            if share.get("machineIdentifier") != machine_id:
                continue
            titles = [
                lib.get("title")
                for lib in share.get("libraries") or []
                if lib.get("title")
            ]
            entry = (bool(share.get("allLibraries")), titles)
            invited_id = share.get("invitedId")
            if invited_id is not None:
                access[invited_id] = entry
            invited = share.get("invited") or {}
            for name in (
                invited.get("email"),
                invited.get("username"),
                share.get("invitedEmail"),
            ):
                if name:
                    access.setdefault(str(name).lower(), entry)
        return access

    def _extract_library_names_from_share(self, server_share) -> list[str]:
        """Extract library names from Plex server share object."""
        if not server_share:
            return []

        # Get sections (API varies by plexapi version)
        try:
            sections_data = server_share.sections()
        except (TypeError, AttributeError):
            sections_data = getattr(server_share, "sections", None)

        if not sections_data:
            return []

        # Handle callable sections
        if callable(sections_data):
            try:
                sections_data = sections_data()
            except Exception as exc:
                logging.warning(f"PLEX: Failed to call sections(): {exc}")
                return []

        # Extract library names (skip non-shared sections)
        return [
            section.title
            for section in sections_data or []
            if getattr(section, "title", None)
            and not (hasattr(section, "shared") and section.shared is False)
        ]

    # Pages show posters at about 120 x 180 px. This size is sharp on a
    # high-density screen and is much smaller than the original image.
    SMALL_IMAGE_WIDTH = 240
    SMALL_IMAGE_HEIGHT = 360

    @staticmethod
    def _poster_key(item) -> str | None:
        """Return the image key that plexapi uses for posterUrl."""
        for attr in ("thumb", "parentThumb", "grandparentThumb"):
            value = getattr(item, attr, None)
            if value:
                return str(value)
        return None

    def _small_image_url(self, key: str | None) -> str | None:
        """Return the URL of a small copy of a Plex image.

        A relative key goes through the Plex photo transcoder. The inner
        ``url`` parameter stays relative and has no token. The outer URL has
        the token, and the image proxy removes it and sends it as a header.
        An absolute URL (an online image) stays as it is.
        """
        if not key:
            return None
        if key.startswith(("http://", "https://")):
            return key
        if getattr(self.server, "transcoderPhoto", True) is False:
            return self.server.url(key, includeToken=True)
        return self.server.transcodeImage(
            key,
            height=self.SMALL_IMAGE_HEIGHT,
            width=self.SMALL_IMAGE_WIDTH,
            minSize=True,
            upscale=True,
        )

    def get_movie_posters(self, limit: int = 10) -> list[str]:
        """Get movie poster URLs for background display.

        The background is shown before sign-in, so only libraries the admin
        has enabled are used. A server that has never been scanned has no
        library rows and uses every movie section.
        """
        if not self.url:
            return []

        enabled = enabled_library_names(self.server_id)
        poster_urls = []
        try:
            # Get movie libraries
            for library in self.server.library.sections():
                if library.type == "movie" and library_name_selected(
                    getattr(library, "title", None), enabled
                ):
                    # Get recent movies from this library
                    movies = library.recentlyAdded(maxresults=limit)
                    for movie in movies[:limit]:
                        poster_url = self._small_image_url(self._poster_key(movie))

                        if poster_url:
                            # Generate secure proxy URL with opaque token
                            proxied_url = self.generate_image_proxy_url(poster_url)
                            poster_urls.append(proxied_url)

                        if len(poster_urls) >= limit:
                            break

                    if len(poster_urls) >= limit:
                        break
        except Exception as e:
            # Log error but don't break the login process
            import logging

            logging.warning(f"Failed to fetch movie posters: {e}")

        return poster_urls[:limit]

    def get_recent_items(
        self,
        library_id: str | None = None,
        limit: int = 10,
        library_names: Collection[str] | None = None,
    ) -> list[dict]:
        """Get the newest items of all the selected Plex libraries.

        Each library gives its newest *limit* items. The result is the newest
        *limit* items of all the libraries together, so one library cannot
        fill the list.
        """
        if not self.url:
            return []

        try:
            sections = self._recent_sections(library_id, library_names)
        except Exception as exc:
            logging.debug(f"Failed to list Plex libraries: {exc}")
            return []

        items: list[dict] = []
        for section in sections:
            try:
                recent = section.recentlyAdded(maxresults=limit)
                items.extend(filter(None, map(self._recent_item, recent)))
            except Exception as exc:
                logging.debug(f"Failed to process Plex media item: {exc}")
        return newest_first(items, limit)

    def _recent_sections(
        self, library_id: str | None, library_names: Collection[str] | None
    ) -> list:
        """Return the library sections that give the recent items."""
        if library_id:
            try:
                return [self.server.library.sectionByID(library_id)]
            except Exception:
                return []
        return [
            section
            for section in self.server.library.sections()
            if library_name_selected(section.title, library_names)
        ]

    def _recent_item(self, item) -> dict | None:
        """Return the widget data of a Plex item, or None if it has no poster."""
        thumb_url = self._small_image_url(self._poster_key(item))
        if not thumb_url:
            return None

        year = getattr(item, "year", None) or None
        if year is None:
            with suppress(Exception):
                year = item.originallyAvailableAt.year

        added_at = None
        with suppress(Exception):
            # Use an ISO date, as Jellyfin does.
            added_at = item.addedAt.isoformat() + "Z"

        return {
            "title": getattr(item, "title", "Unknown"),
            "year": year,
            "thumb": self.generate_image_proxy_url(thumb_url),
            "type": getattr(item, "type", "unknown").lower(),
            "added_at": added_at,
        }

    def scan_libraries(
        self, url: str | None = None, token: str | None = None
    ) -> dict[str, str]:
        if url and token:
            try:
                from plexapi.server import PlexServer

                temp_server = PlexServer(
                    url, token, session=get_http_session(), timeout=_PLEX_TIMEOUT
                )
                return {lib.title: lib.title for lib in temp_server.library.sections()}
            except Exception as e:
                logging.error(f"Failed to scan Plex libraries: {e}")
                return {}
        else:
            return self.libraries()

    def create_user(self, *args, **kwargs):
        raise NotImplementedError(
            "PlexClient does not support create_user; use invite_friend or invite_home"
        )

    def _do_join(
        self,
        username: str,  # noqa: ARG002
        password: str,  # noqa: ARG002
        confirm: str,  # noqa: ARG002
        email: str,  # noqa: ARG002
        code: str,  # noqa: ARG002
    ) -> tuple[bool, str]:
        """Interface method - not implemented for Plex (uses OAuth instead)."""
        return (
            False,
            "Plex does not support direct user creation. Users must be invited via email.",
        )

    def invite_friend(
        self,
        email: str,
        sections: list[str],
        allow_sync: bool,
        allow_channels: bool,
        allow_camera_upload: bool = False,
        restrictions: PlexRestrictions | None = None,
    ):
        try:
            self.admin.inviteFriend(
                user=email,
                server=self.server,
                sections=sections,
                allowSync=allow_sync,
                allowChannels=allow_channels,
                allowCameraUpload=allow_camera_upload,
                **(restrictions or PlexRestrictions()).plexapi_kwargs(),
            )
        except Exception as e:
            # Extract human-readable error message and raise custom exception
            error_message = extract_plex_error_message(e)
            logging.error(f"Failed to invite friend {email}: {error_message}")
            raise PlexInvitationError(error_message, e) from e
        finally:
            # The invite adds a user, so the cached user list is out of date.
            _forget_plex_users(self.token)

    def invite_home(
        self,
        email: str,
        sections: list[str],
        allow_sync: bool,
        allow_channels: bool,
        allow_camera_upload: bool = False,
        restrictions: PlexRestrictions | None = None,
    ):
        # plexapi sends the libraries and the filters only for an account that
        # is not yet in the admin's user list. Else it sends the Home invite only.
        try:
            self.admin.createExistingUser(
                user=email,
                server=self.server,
                sections=sections,
                allowSync=allow_sync,
                allowChannels=allow_channels,
                allowCameraUpload=allow_camera_upload,
                **(restrictions or PlexRestrictions()).plexapi_kwargs(),
            )
        except Exception as e:
            # Extract human-readable error message and raise custom exception
            error_message = extract_plex_error_message(e)
            logging.error(f"Failed to invite home user {email}: {error_message}")
            raise PlexInvitationError(error_message, e) from e
        finally:
            # The invite adds a user, so the cached user list is out of date.
            _forget_plex_users(self.token)

    def get_user(self, db_id: int) -> dict:
        """Get user info in legacy format for backward compatibility."""
        details = self.get_user_details(db_id)

        # Convert to legacy Plex format
        return {
            "Name": details.username,
            "Id": details.user_id,
            "Configuration": {
                "admin": details.is_admin,
                "allowSync": details.allow_downloads,
                "allowChannels": details.allow_live_tv,
                "allowCameraUpload": details.allow_camera_upload,
            },
            "Policy": {},
        }

    def get_user_details(self, user_identifier: str | int) -> "MediaUserDetails":
        """Get detailed user information from database (no API calls)."""
        from app.services.media.user_details import MediaUserDetails, UserLibraryAccess

        user = db.session.get(User, user_identifier)
        if not user:
            raise ValueError(f"No user found with id {user_identifier}")

        # Build library access from stored names
        library_names = user.get_accessible_libraries()
        library_access = None

        if library_names:
            libs_by_name = {
                lib.name: lib
                for lib in Library.query.filter(
                    Library.server_id == self.server_id,
                    Library.name.in_(library_names),
                ).all()
            }
            library_access = [
                UserLibraryAccess(
                    library_id=lib.external_id
                    if (lib := libs_by_name.get(name))
                    else f"plex_{name}",
                    library_name=name,
                    has_access=True,
                )
                for name in library_names
            ]

        return MediaUserDetails(
            user_id=str(user.id),
            username=user.username,
            email=user.email,
            is_admin=user.is_admin or False,
            is_enabled=True,
            created_at=None,
            last_active=None,
            allow_downloads=user.allow_downloads or False,
            allow_live_tv=user.allow_live_tv or False,
            allow_camera_upload=user.allow_camera_upload or False,
            library_access=library_access,
        )

    def update_user_restrictions(
        self, email: str, restrictions: PlexRestrictions
    ) -> bool:
        """Set the label and rating filters of an existing share.

        Uses plexapi updateFriend. plexapi 4.18.3 sends filterMusic only when
        allowChannels is a dict, so this call does not change music filters.

        Returns:
            bool: True if plex.tv accepted the filters, False otherwise
        """
        log = structlog.get_logger()
        if restrictions.music:
            log.warning("Plex music restrictions not applied", email=email)
        try:
            self.admin.updateFriend(email, self.server, **restrictions.plexapi_kwargs())
        except Exception as e:
            log.error(
                "Failed to set Plex restrictions",
                email=email,
                error=extract_plex_error_message(e),
            )
            return False
        return True

    def update_user(self, info: dict, form: dict) -> None:
        self.admin.updateFriend(
            info["Name"],
            self.server,
            allowSync=bool(form.get("allowSync")),
            allowChannels=bool(form.get("allowChannels")),
            allowCameraUpload=bool(form.get("allowCameraUpload")),
        )

    def _get_all_library_global_ids(self) -> dict[str, int]:
        """Get mapping of all server libraries (name -> global ID).

        This fetches library information from the Plex server's own libraries endpoint,
        which includes the global library section IDs needed for the sharing API.

        Returns:
            dict: Mapping of library title to global ID {title: id}
        """
        try:
            base = "https://plex.tv"
            url = f"{base}/api/v2/servers/{self.server.machineIdentifier}"

            params = {
                "X-Plex-Product": "Wizarr",
                "X-Plex-Version": "1.0",
                "X-Plex-Client-Identifier": self.admin.uuid,
                "X-Plex-Token": self.admin.authToken,
                "X-Plex-Platform": "Web",
                "X-Plex-Features": "external-media,indirect-media,hub-style-list",
                "X-Plex-Language": "en",
            }

            headers = {"Accept": "application/json"}

            resp = self.admin._session.get(
                url, params=params, headers=headers, timeout=_PLEX_TIMEOUT
            )
            resp.raise_for_status()
            server_data = resp.json()

            # Extract libraries from server data (Plex uses 'librarySections' key)
            libraries = server_data.get("librarySections", [])

            library_map = {}

            for lib in libraries:
                title = lib.get("title")
                lib_id = lib.get("id")
                if title and lib_id:
                    library_map[title] = lib_id

            logging.debug(f"Found {len(library_map)} libraries with global IDs")
            return library_map

        except Exception as e:
            logging.error(f"Failed to get library global IDs: {e}", exc_info=True)
            return {}

    def _fetch_owned_shares(self) -> list[dict]:
        """GET all accepted shares that the admin owns, on all servers.

        Raises on a network or HTTP error.
        """
        base = "https://clients.plex.tv"
        url = f"{base}/api/v2/shared_servers/owned/accepted"

        params = {
            "X-Plex-Product": "Wizarr",
            "X-Plex-Version": "1.0",
            "X-Plex-Client-Identifier": self.admin.uuid,
            "X-Plex-Token": self.admin.authToken,
            "X-Plex-Platform": "Web",
            "X-Plex-Platform-Version": "1.0",
            "X-Plex-Features": "external-media,indirect-media,hub-style-list",
            "X-Plex-Language": "en",
        }

        headers = {"Accept": "application/json"}

        resp = self.admin._session.get(
            url, params=params, headers=headers, timeout=_PLEX_TIMEOUT
        )
        resp.raise_for_status()
        return resp.json()

    def _get_share_data(self, email: str) -> dict | None:
        """Get the complete share data for a user.

        Returns the full share object which includes the shared_server ID
        and the library mappings with their global IDs.

        Args:
            email: User's email address

        Returns:
            dict: The share data, or None if not found
        """
        try:
            # First, try to get the Plex user object to find their ID
            plex_user_id = None
            try:
                plex_user = self._find_plex_user(email)
                if plex_user:
                    plex_user_id = getattr(plex_user, "id", None)
            except Exception as exc:
                # If getting by email fails, might not exist or different identifier
                logging.debug(f"Could not get Plex user by email {email}: {exc}")

            # GET the list of owned/accepted shares
            shared_servers = self._fetch_owned_shares()

            # Find the share matching this server and user
            for share in shared_servers:
                # Check if this share is for our server
                if share.get("machineIdentifier") != self.server.machineIdentifier:
                    continue

                # Try matching by Plex user ID first (most reliable)
                if plex_user_id and share.get("invitedId") == plex_user_id:
                    return share

                # Fallback: Try matching by email/username
                invited = share.get("invited", {})
                invited_email = (
                    invited.get("email")
                    or invited.get("username")
                    or share.get("invitedEmail")
                )

                if invited_email and invited_email.lower() == email.lower():
                    return share

            logging.warning(
                f"No shared_server found for {email} on server {self.server.friendlyName}"
            )
            return None
        except Exception as e:
            logging.error(f"Failed to get share data for {email}: {e}")
            return None

    def _get_shared_server_id(self, email: str) -> int | None:
        """Get the shared_server ID from the admin's perspective."""
        share = self._get_share_data(email)
        return share.get("id") if share else None

    def _get_current_plex_state(self, email: str) -> tuple[dict, list | None]:
        """Get current permissions and library access for a Plex user.

        Args:
            email: User's email address

        Returns:
            Tuple of (permissions_dict, sections_list)
            permissions_dict has keys: allow_downloads, allow_live_tv, allow_camera_upload
            sections_list is either None or a list of LibrarySection objects
        """
        plex_user = self.admin.user(email)
        if not plex_user:
            raise ValueError(f"Plex user not found: {email}")

        # Extract current permissions
        permissions = self._extract_plex_permissions(plex_user)

        # Find this server's share for the user
        matching_share = next(
            (
                s
                for s in getattr(plex_user, "servers", []) or []
                if getattr(s, "machineIdentifier", None)
                == self.server.machineIdentifier
            ),
            None,
        )

        # Get current sections (libraries) for this user
        sections = None
        if matching_share:
            library_names = self._extract_library_names_from_share(matching_share)
            # Convert library names to section objects
            if library_names:
                all_sections = self.server.library.sections()
                sections = [s for s in all_sections if s.title in library_names]

        return permissions, sections

    def update_user_permissions(
        self, _user_identifier: str, _permissions: dict[str, bool]
    ) -> bool:
        """Update user permissions on Plex using the shared_servers API.

        Args:
            _user_identifier: User's email address
            _permissions: Dict with keys: allow_downloads, allow_live_tv, allow_camera_upload

        Returns:
            bool: True if successful, False otherwise
        """
        try:
            # Get the shared_server ID
            shared_server_id = self._get_shared_server_id(_user_identifier)
            if not shared_server_id:
                logging.error(f"Could not find shared_server ID for {_user_identifier}")
                return False

            # Get current library section IDs to preserve them
            # Use share data to get the global library IDs
            share = self._get_share_data(_user_identifier)
            if not share:
                logging.error(f"Could not get share data for {_user_identifier}")
                return False

            section_ids = [lib["id"] for lib in share.get("libraries", [])]

            # Build settings with new permissions
            settings = {
                "allowSync": _permissions.get("allow_downloads", False),
                "allowChannels": _permissions.get("allow_live_tv", False),
                "allowCameraUpload": _permissions.get("allow_camera_upload", False),
                "filterMovies": "",
                "filterMusic": "",
                "filterPhotos": None,
                "filterTelevision": "",
                "filterAll": None,
                "allowSubtitleAdmin": False,
                "allowTuners": 0,
            }

            # Call the custom API method
            success = update_shared_server(
                self.admin, shared_server_id, settings, section_ids
            )

            if success:
                logging.info(
                    f"Successfully updated permissions for {_user_identifier} via shared_servers API"
                )

            return success
        except Exception as e:
            logging.error(f"Failed to update permissions for {_user_identifier}: {e}")
            return False

    def update_user_libraries(
        self, _user_identifier: str, _library_names: list[str] | None
    ) -> bool:
        """Update user's library access on Plex using the shared_servers API.

        Args:
            _user_identifier: User's email address
            _library_names: List of library names to grant access to, or None for all libraries

        Returns:
            bool: True if successful, False otherwise
        """
        try:
            # Get the shared_server ID
            shared_server_id = self._get_shared_server_id(_user_identifier)
            if not shared_server_id:
                logging.error(f"Could not find shared_server ID for {_user_identifier}")
                return False

            # Get current permissions to preserve them
            current_perms, _ = self._get_current_plex_state(_user_identifier)

            # Get the share data to access library ID mappings
            share = self._get_share_data(_user_identifier)
            if not share:
                logging.error(f"Could not get share data for {_user_identifier}")
                return False

            # Log current share state
            current_libs = share.get("libraries", [])
            logging.info(
                f"Current libraries in share: {[lib['title'] for lib in current_libs]}"
            )
            logging.info(
                f"Current library IDs in share: {[lib['id'] for lib in current_libs]}"
            )

            # Get library global IDs from database (external_id stores the global ID)
            # This assumes libraries have been scanned and stored correctly
            from app.models import Library

            section_ids = []
            if _library_names is not None:
                logging.info(f"Requested libraries: {_library_names}")
                libraries = (
                    Library.query.filter_by(server_id=self.server_id)
                    .filter(Library.name.in_(_library_names))
                    .all()
                )

                for lib in libraries:
                    section_ids.append(int(lib.external_id))
                    logging.info(f"  ✓ {lib.name} -> {lib.external_id}")

                # Check for missing libraries
                found_names = {lib.name for lib in libraries}
                missing = set(_library_names) - found_names
                for name in missing:
                    logging.warning(
                        f"  ✗ Library '{name}' not found in database (scan libraries to fix)"
                    )

                logging.info(f"Converted to section IDs: {section_ids}")
            else:
                # None means all libraries - get all enabled libraries for this server
                libraries = Library.query.filter_by(
                    server_id=self.server_id, enabled=True
                ).all()
                section_ids = [int(lib.external_id) for lib in libraries]
                logging.info(f"Using all library IDs: {section_ids}")

            # Build settings with preserved permissions
            settings = {
                "allowSync": current_perms["allow_downloads"],
                "allowChannels": current_perms["allow_live_tv"],
                "allowCameraUpload": current_perms["allow_camera_upload"],
                "filterMovies": "",
                "filterMusic": "",
                "filterPhotos": None,
                "filterTelevision": "",
                "filterAll": None,
                "allowSubtitleAdmin": False,
                "allowTuners": 0,
            }

            # Call the custom API method
            success = update_shared_server(
                self.admin, shared_server_id, settings, section_ids
            )

            if success:
                logging.info(
                    f"Successfully updated library access for {_user_identifier} via shared_servers API"
                )

            return success
        except Exception as e:
            logging.error(
                f"Failed to update library access for {_user_identifier}: {e}"
            )
            return False

    def enable_user(self, user_id: str) -> bool:  # noqa: ARG002
        """Enable a user account on Plex.

        Args:
            user_id: The user's Plex ID (unused - Plex doesn't support enable/disable)

        Returns:
            bool: True if the user was successfully enabled, False otherwise
        """
        try:
            # Plex doesn't have a direct disable/enable feature
            # Return False to indicate this operation is not supported
            structlog.get_logger().warning(
                "Plex does not support disabling/enabling users"
            )
            return False
        except Exception as e:
            structlog.get_logger().error(f"Failed to enable Plex user: {e}")
            return False

    def disable_user(self, user_id: str) -> bool:
        """Disable a user account on Plex.

        Note: Plex doesn't have a direct disable feature for managed users.
        This implementation removes all library access which effectively disables the account.

        Args:
            user_id: The user's Plex ID

        Returns:
            bool: True if the user was successfully disabled, False otherwise
        """
        try:
            # For Plex, we remove all library access to effectively disable the user
            user = self.admin.user(user_id)
            if user:
                user.removeFriend()
                return True
            return False
        except Exception as e:
            structlog.get_logger().error(f"Failed to disable Plex user: {e}")
            return False

    def delete_user(self, email: str) -> None:
        """Remove a user from the Plex server.

        Raises if Plex could not remove them. A user Plex no longer lists
        counts as removed.
        """
        admin = self.admin
        # plexapi downloads the full user list each time it gets a user by
        # email. Find the user one time (from a short-lived cache) and give
        # the user object to plexapi, so it does not download the list again.
        plex_user = self._find_plex_user(email)
        if plex_user is None:
            logging.info("Plex user %s is already removed", email)
            self.account_was_gone = True
            return

        home_error: Exception | None = None
        try:
            if getattr(plex_user, "home", False):
                try:
                    admin.removeHomeUser(plex_user)
                    return
                except NotFound:
                    raise
                except Exception as exc:
                    home_error = exc
                    logging.debug(
                        "Plex: could not remove %s as a home user (%s)", email, exc
                    )
            admin.removeFriend(plex_user)
        except NotFound:
            if home_error is not None:
                # "Not a friend" does not say that the Home user is removed.
                raise home_error from None
            logging.info("Plex user %s is already removed", email)
            self.account_was_gone = True
        finally:
            _remove_from_cached_plex_users(getattr(self, "token", None), plex_user)

    # Plex users are matched on the e-mail. The token column has no Plex id.
    _user_key = "email"

    def _fetch_remote_users(self) -> dict[str, Any]:
        """Return the plex.tv users that have access to this server, by e-mail."""
        try:
            admin_users = self.admin.users()
        except Exception as e:
            self._forget_admin_on_error(e)
            raise
        _store_plex_users(getattr(self, "token", None), admin_users)

        return self._filter_users_for_server(admin_users, self.server.machineIdentifier)

    # The join stores the row and then sends the invite. For a moment
    # plex.tv has no invite and no user for the row. When the join fails
    # there, the row stays without an account: the first sync after this
    # time prunes it.
    _prune_min_age = datetime.timedelta(minutes=10)

    def _keys_not_to_prune(self, keys: set[str]) -> set[str]:
        """Keep the row of a guest whose invite is not accepted yet.

        The join stores the row and then sends the invite. plex.tv puts the
        guest on the user list only after the guest accepts the invite. The
        join accepts it in a second thread, and that can fail. Without the
        row, the sync adds a row with no expiry when the guest accepts
        later, and the access never ends.

        An invite that lists servers keeps only the rows of those servers.
        An invite that lists none (Plex Home) keeps the row. E-mails are
        compared without case. An invite gives no row to a person that
        Wizarr does not know.

        A guest who accepts after the sync read the user list and before
        it reads the invites is on neither. So when a row is still to be
        pruned, the user list is read from plex.tv one more time.

        The moment after the join stored the row and before plex.tv has
        the invite is covered by ``_prune_min_age``.
        """
        machine_id = self.server.machineIdentifier
        invited = self._emails_with_pending_invite(machine_id)
        kept = {key for key in keys if key and key.lower() in invited}
        if keys - kept:
            # Not from the cache of ``_find_plex_user``: plexapi asks plex.tv
            # on each call of users().
            try:
                admin_users = self.admin.users()
            except Exception as e:
                logging.warning("Plex: failed to read the user list again: %s", e)
                self._forget_admin_on_error(e)
                raise
            listed = {
                email.lower()
                for email in self._filter_users_for_server(admin_users, machine_id)
            }
            kept |= {key for key in keys if key and key.lower() in listed}
        return kept

    def _emails_with_pending_invite(self, machine_id: str) -> set[str]:
        """Return the e-mails, in lower case, that the admin invited here."""
        global _invites_endpoint_gone_logged
        try:
            invites = self.admin.pendingInvites(includeSent=True, includeReceived=False)
        except Exception as e:
            # plexapi gives NotFound for 404. For 410 the status is only in
            # the text: "(410) gone; <url> ...".
            if isinstance(e, NotFound) or (
                isinstance(e, BadRequest) and str(e).startswith("(410)")
            ):
                # plex.tv retired the endpoint. No invite can be read, now
                # and in the next sync: prune as without this check.
                if not _invites_endpoint_gone_logged:
                    _invites_endpoint_gone_logged = True
                    logging.warning(
                        "Plex: plex.tv does not give the pending invites any "
                        "more (%s). The user sync cannot keep a guest whose "
                        "invite is pending.",
                        e,
                    )
                return set()
            logging.warning("Plex: failed to read the pending invites: %s", e)
            self._forget_admin_on_error(e)
            raise

        invited = set()
        for invite in invites:
            email = getattr(invite, "email", None)
            servers = getattr(invite, "servers", None) or []
            if email and (
                not servers or any(s.machineIdentifier == machine_id for s in servers)
            ):
                invited.add(email.lower())
        return invited

    def _new_user_row(self, remote_user: Any) -> User:
        return User(
            username=getattr(remote_user, "title", "Unknown"),
            token="None",  # noqa: S106  # Placeholder string, not actual password
            code="None",
        )

    def _user_sync_context(
        self, remote_users: dict[str, Any]
    ) -> dict[Any, tuple[bool, list[str]]] | None:
        """Get the library access of all users with one plex.tv call."""
        if not remote_users:
            return None
        return self._get_library_access_by_user(self.server.machineIdentifier)

    def _apply_remote_user(
        self,
        user: User,
        remote_user: Any,
        context: dict[Any, tuple[bool, list[str]]] | None,
    ) -> None:
        # Sync all permissions and library access (no network calls here)
        self._sync_user_permissions(user, remote_user, context)

    def _get_user_identifier_for_details(self, user: User) -> str | int | None:
        """Plex uses database ID for get_user_details."""
        return user.id

    def now_playing(self) -> list[dict]:
        """Return the active sessions on this server.

        Raises on connection and transport errors, so a caller can tell a
        failed poll from a server with no sessions. Returns [] only when the
        server reports no sessions.
        """
        try:
            sessions = self.server.sessions()
        except Exception as exc:
            self._forget_server_on_error(exc)
            raise

        now_playing_sessions = []
        for session in sessions:
            try:
                session_info = self._now_playing_entry(session)
            except _TRANSPORT_ERRORS as exc:
                self._forget_server_on_error(exc)
                raise
            except Exception as exc:
                # One bad session must not hide the other sessions.
                logging.warning(f"Failed to read a Plex session: {exc}")
                continue
            if session_info is not None:
                now_playing_sessions.append(session_info)

        return now_playing_sessions

    def _now_playing_entry(self, session) -> dict | None:
        """Convert one plexapi session to a now-playing dict."""
        view_offset = getattr(session, "viewOffset", None)
        if view_offset is None:
            return None

        progress = 0.0
        duration = getattr(session, "duration", None)
        if duration and view_offset:
            progress = max(0.0, min(1.0, view_offset / duration))

        media_type = getattr(session, "type", "unknown").lower()

        media_title = getattr(session, "title", "Unknown")
        if media_type == "episode":
            grandparent_title = getattr(session, "grandparentTitle", "")
            season_num = getattr(session, "parentIndex", None)
            episode_num = getattr(session, "index", None)
            if grandparent_title:
                media_title = f"{grandparent_title}"
                if season_num and episode_num:
                    media_title += f" S{season_num:02d}E{episode_num:02d}"
                media_title += f" - {getattr(session, 'title', '')}"

        players = getattr(session, "players", [])
        state = "stopped"
        if players:
            player_state = getattr(players[0], "state", "stopped")
            state = {
                "paused": "paused",
                "playing": "playing",
                "buffering": "buffering",
            }.get(player_state, "stopped")

        user_info = "Unknown User"
        usernames = getattr(session, "usernames", None)
        users = getattr(session, "users", None)
        if usernames:
            user_info = usernames[0]
        elif users:
            user_info = users[0].title

        client_name = device_name = ""
        if players:
            client_name = getattr(players[0], "product", "")
            device_name = getattr(players[0], "title", "")

        artwork_url = None
        fallback_artwork_url = None
        images_attr = getattr(session, "image", None)
        if images_attr:
            images_list = (
                images_attr
                if isinstance(images_attr, list | tuple | set)
                else [images_attr]
            )
            for img in images_list:
                if getattr(img, "type", None) == "coverPoster":
                    img_key = getattr(img, "key", None) or getattr(img, "thumb", None)
                    if img_key:
                        artwork_url, fallback_artwork_url = self._artwork_urls(img_key)
                    elif getattr(img, "thumbUrl", None):
                        artwork_url = img.thumbUrl
                    elif getattr(img, "url", None):
                        artwork_url = img.url
                    if artwork_url:
                        break

        for attr in ("grandparentThumb", "parentThumb", "art"):
            if artwork_url is not None:
                break
            val = getattr(session, attr, None)
            if val:
                artwork_url, fallback_artwork_url = self._artwork_urls(val)

        thumb_key = self._poster_key(session)
        thumbnail_url = self._small_image_url(thumb_key)
        if artwork_url is None and thumb_key:
            artwork_url, fallback_artwork_url = self._artwork_urls(thumb_key)

        # Check for transcoding using Plex API structure
        is_transcoding = False
        transcode_speed = None
        media_list = getattr(session, "media", [])

        # Method 1: Check for TranscodeSession using python-plexapi properties
        # This is the most reliable method as it directly reflects the actual transcoding state
        transcode_session = getattr(session, "transcodeSession", None)
        if transcode_session:
            # TranscodeSession object has videoDecision and audioDecision attributes
            video_decision = getattr(transcode_session, "videoDecision", None)
            audio_decision = getattr(transcode_session, "audioDecision", None)

            # Only consider it transcoding if either video or audio is actually being transcoded
            # "copy" and "direct" mean no transcoding is happening
            if video_decision == "transcode" or audio_decision == "transcode":
                is_transcoding = True
                transcode_speed = getattr(transcode_session, "speed", None)

        # Method 2: Check transcodeSessions list property (fallback)
        if not is_transcoding and not transcode_session:
            transcode_sessions = getattr(session, "transcodeSessions", [])
            if transcode_sessions:
                # Check each transcode session for actual transcoding
                for ts in transcode_sessions:
                    ts_video_decision = getattr(ts, "videoDecision", None)
                    ts_audio_decision = getattr(ts, "audioDecision", None)
                    if (
                        ts_video_decision == "transcode"
                        or ts_audio_decision == "transcode"
                    ):
                        is_transcoding = True
                        transcode_speed = getattr(ts, "speed", None)
                        break

        video_codec = audio_codec = container = video_resolution = None
        if media_list:
            media_obj = media_list[0]
            video_codec = getattr(media_obj, "videoCodec", None)
            audio_codec = getattr(media_obj, "audioCodec", None)
            container = getattr(media_obj, "container", None)
            video_resolution = getattr(media_obj, "videoResolution", None)

        transcoding_info = {
            "is_transcoding": is_transcoding,
            "video_codec": video_codec,
            "audio_codec": audio_codec,
            "container": container,
            "video_resolution": video_resolution,
            "transcoding_speed": transcode_speed,
            "direct_play": not is_transcoding,
        }

        return {
            "user_name": user_info,
            "media_title": media_title,
            "media_type": media_type,
            "progress": progress,
            "state": state,
            "session_id": str(getattr(session, "sessionKey", "")),
            "client": client_name,
            "device_name": device_name,
            "position_ms": getattr(session, "viewOffset", 0),
            "duration_ms": getattr(session, "duration", 0),
            "artwork_url": artwork_url,
            "fallback_artwork_url": fallback_artwork_url,
            "transcoding_info": transcoding_info,
            "thumbnail_url": thumbnail_url,
        }

    def _artwork_urls(self, key) -> tuple[str | None, str | None]:
        """Return (small image URL, full image URL) for a now-playing image.

        The card shows the small image. The browser loads the full image only
        if the small image fails, for example if the photo transcoder fails.
        """
        key = str(key)
        if key.startswith("http"):
            return key, None
        small_url = self._small_image_url(key)
        full_url = self.server.url(key, includeToken=True)
        return small_url, (full_url if full_url != small_url else None)

    def statistics(self):
        try:
            stats = {
                "library_stats": {},
                "user_stats": {},
                "server_stats": {},
                "content_stats": {},
            }

            # Try to get session information from the local server
            try:
                sessions = self.server.sessions()
                transcode_sessions = self.server.transcodeSessions()
            except Exception as e:
                logging.warning(f"Failed to get Plex session info: {e}")
                self._forget_server_on_error(e)
                sessions = []
                transcode_sessions = []

            # Count the users in the database. list_users() does a full
            # plex.tv sync with database writes, which is too slow and too
            # heavy for a statistics view. The user sync keeps the count
            # up to date.
            stats["user_stats"] = {
                "total_users": self.get_user_count(),
                "active_sessions": len(sessions),
            }

            # Try to get server stats
            try:
                stats["server_stats"] = {
                    "version": getattr(self.server, "version", "Unknown"),
                    "transcoding_sessions": len(transcode_sessions),
                }
            except Exception as e:
                logging.error(f"Failed to get Plex server stats: {e}")
                stats["server_stats"] = {
                    "version": "Unknown",
                    "transcoding_sessions": 0,
                    "error": str(e),
                }

            return stats

        except Exception as e:
            logging.error(f"Failed to get Plex statistics: {e}")
            return {
                "library_stats": {},
                "user_stats": {"total_users": 0, "active_sessions": 0},
                "server_stats": {"version": "Unknown", "transcoding_sessions": 0},
                "content_stats": {},
                "error": str(e),
            }

    def get_user_count(self) -> int:
        """Get lightweight user count from database without triggering Plex.tv sync."""
        try:
            # Count existing users in database for this server instead of calling list_users()
            from app.models import MediaServer, User

            if hasattr(self, "server_id") and self.server_id:
                count = User.query.filter_by(server_id=self.server_id).count()
            else:
                # Fallback for legacy settings: find MediaServer for this server type
                servers = MediaServer.query.filter_by(server_type="plex").all()
                if servers:
                    server_ids = [s.id for s in servers]
                    count = User.query.filter(User.server_id.in_(server_ids)).count()
                else:
                    # Ultimate fallback: try Plex API (expensive)
                    try:
                        users = self.list_users()
                        count = len(users) if users else 0
                    except Exception as api_error:
                        logging.warning(f"Plex API fallback failed: {api_error}")
                        count = 0
            return count
        except Exception as e:
            logging.error(f"Failed to get Plex user count from database: {e}")
            return 0

    def get_server_info(self) -> dict:
        """Get lightweight server information without triggering user sync."""
        try:
            # Get basic server info and session counts without calling list_users()
            sessions = []
            transcode_sessions = []

            try:
                sessions = self.server.sessions()
                transcode_sessions = self.server.transcodeSessions()
            except Exception as e:
                logging.warning(f"Failed to get Plex session info: {e}")
                self._forget_server_on_error(e)

            # After a failed connection, self.server raises at once (no second
            # attempt), and the except block below returns the defaults.
            return {
                "version": getattr(self.server, "version", "Unknown"),
                "transcoding_sessions": len(transcode_sessions),
                "active_sessions": len(sessions),
            }
        except Exception as e:
            logging.error(f"Failed to get Plex server info: {e}")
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
                "library_stats": {},  # Minimal for health cards
                "content_stats": {},  # Minimal for health cards
            }
        except Exception as e:
            logging.error(f"Failed to get Plex readonly statistics: {e}")
            return {
                "user_stats": {"total_users": 0, "active_sessions": 0},
                "server_stats": {"version": "Unknown", "transcoding_sessions": 0},
                "library_stats": {},
                "content_stats": {},
                "error": str(e),
            }


# ─── Invite & onboarding ────────────────────────────────────────────────


def _provision_companions(app, token: str, server_id: int) -> None:
    """Create the invited Plex user on opted-in companions, in the background.

    Needs its own app context: the request that started it is long gone by the
    time this finishes.
    """
    with app.app_context():
        try:
            from app.services.ombi_client import provision_plex_user_on_connections

            provision_plex_user_on_connections(token, server_id)
        except Exception as exc:
            logging.warning("Companion provisioning failed: %s", exc)


def oauth_account(token: str) -> tuple[str, str]:
    """Return the username and the email of the Plex account of an OAuth token."""
    account = MyPlexAccount(token=token)
    return account.username, account.email


def handle_oauth_token(app, token: str, code: str) -> list[int]:
    """Share the invite's Plex servers with the account of this OAuth token.

    Returns the ids of the User rows created, in server order.
    """
    created_user_ids: list[int] = []
    with app.app_context():
        account = MyPlexAccount(token=token)
        email = account.email

        inv = Invitation.query.filter_by(code=code).first()
        servers: list[MediaServer] = []

        if inv and inv.servers:
            # A single Plex OAuth token can authorize shares on every Plex server
            # attached to the invite. Non-Plex servers continue through the
            # password-based step after this route returns.
            plex_servers = [s for s in inv.servers if s.server_type == "plex"]
            servers = plex_servers or [inv.servers[0]]
        elif inv and inv.server:
            # Fallback to legacy single server relationship
            servers = [inv.server]
        else:
            # Last resort fallback
            fallback_server = MediaServer.query.first()
            if fallback_server:
                servers = [fallback_server]

        if inv and inv.max_people:
            # Share only the servers that this person does not have yet.
            from app.services.invites import unused_servers

            servers = unused_servers(inv, servers)

        if not servers:
            raise ValueError("No media server found")

        from flask import current_app

        from app.services.expiry import calculate_user_expiry

        for server in servers:
            server_id = server.id

            db.session.query(User).filter(
                User.email == email, User.server_id == server_id
            ).delete(synchronize_session=False)
            db.session.commit()

            expires = calculate_user_expiry(inv, server_id) if inv else None

            client = PlexClient(media_server=server)
            new_user = client._create_user_with_identity_linking(
                {
                    "token": token,
                    "email": email,
                    "username": account.username,
                    "code": code,
                    "expires": expires,
                    "server_id": server_id,
                }
            )
            db.session.commit()
            created_user_ids.append(new_user.id)

            _invite_user(email, code, new_user.id, server)

            # Create the user on any request system that asked for it, while we
            # still hold their token. Otherwise their first visit there is a
            # login screen, and watchlist syncing has no token to work with
            # until they get to it.
            #
            # Off the request thread so a slow or unreachable companion cannot
            # hold up the invite, and best effort throughout: a companion
            # failing must never break an invite the user just accepted.
            try:
                from app.services.ombi_client import (
                    has_plex_provisioning_connections,
                )

                if has_plex_provisioning_connections(server_id):
                    threading.Thread(
                        target=_provision_companions,
                        args=(current_app._get_current_object(), token, server_id),  # type: ignore
                        daemon=True,
                    ).start()
            except Exception as exc:
                logging.warning("Companion provisioning failed: %s", exc)

            # Mark invitation as used for this server
            if inv:
                from app.services.invites import mark_server_used

                mark_server_used(inv, server_id, new_user)

            # Pass only what we need: server credentials and Flask app instance
            # Use the specific server being processed for this invitation
            post_setup_client = PlexClient(media_server=server)
            server_url = post_setup_client.url
            api_token = post_setup_client.token
            threading.Thread(
                target=_post_join_setup,
                args=(current_app._get_current_object(), server_url, api_token, token),  # type: ignore
                daemon=True,
            ).start()

        notify(
            "User Joined",
            f"User {account.username} has joined your server!",
            "tada",
            event_type="user_joined",
        )
    return created_user_ids


def _invite_user(email: str, code: str, _user_id: int, server: MediaServer) -> None:
    inv = Invitation.query.filter_by(code=code).first()
    if not inv:
        raise ValueError(f"No invitation found with code {code}")

    client = get_client_for_media_server(server)

    # Use library names, not IDs (PlexAPI expects names or LibrarySection objects)
    libs = (
        [lib.name for lib in inv.libraries if lib.server_id == server.id]
        if inv.libraries
        else []
    )

    if not libs:
        libs = [
            lib.name
            for lib in Library.query.filter_by(enabled=True, server_id=server.id).all()
        ]

    allow_sync = bool(inv.allow_downloads)
    allow_tv = bool(inv.allow_live_tv)
    allow_camera_upload = bool(inv.allow_mobile_uploads)
    restrictions = PlexRestrictions.from_invitation(inv)
    send_invite = client.invite_home if inv.plex_home else client.invite_friend

    try:
        send_invite(
            email, libs, allow_sync, allow_tv, allow_camera_upload, restrictions
        )
    except PlexInvitationError as e:
        if "already sharing" in e.message.lower():
            # User already has a share — update libraries and permissions instead
            structlog.get_logger().info(
                "User already has share, updating libraries and permissions",
                email=email,
            )
            permissions = {
                "allow_downloads": allow_sync,
                "allow_live_tv": allow_tv,
                "allow_camera_upload": allow_camera_upload,
            }
            client.update_user_libraries(email, libs if libs else None)
            client.update_user_permissions(email, permissions)
            # The two calls above clear the filters of the share.
            if restrictions:
                client.update_user_restrictions(email, restrictions)
        else:
            # Re-raise PlexInvitationError to preserve the user-friendly message
            raise
    except Exception as e:
        # Handle any other unexpected errors
        error_message = extract_plex_error_message(e)
        logging.error(f"Unexpected error inviting {email} to Plex: {error_message}")
        raise PlexInvitationError(error_message, e) from e

    logging.info("Invited %s to Plex", email)

    db.session.commit()


def _post_join_setup(app, server_url: str, api_token: str, token: str):  # noqa: ARG001
    with app.app_context():
        try:
            user = MyPlexAccount(token=token)
            # use username as the v2 API returns only username, not e-mail.
            # The shared admin account is the same account that
            # PlexServer.myPlexAccount() returns, without two extra requests.
            admin_account = _get_plex_account(api_token)
            user.acceptInvite(admin_account.username)
            user.enableViewStateSync()
            _opt_out_online_sources(user)
        except ValueError as exc:
            if "No pending invite" in str(exc):
                # This is expected - the invite was already accepted in the main flow
                logging.info(
                    "Invite already accepted, proceeding with remaining setup: %s", exc
                )
                try:
                    # Still try to enable view state sync and opt out of online sources
                    user = MyPlexAccount(token=token)
                    user.enableViewStateSync()
                    _opt_out_online_sources(user)
                except Exception as setup_exc:
                    logging.warning("Partial post-join setup failed: %s", setup_exc)
            else:
                logging.error("Post-join setup failed with ValueError: %s", exc)
        except Exception as exc:
            logging.error("Post-join setup failed: %s", exc)


def _opt_out_online_sources(user: MyPlexAccount):
    online_sources = user.onlineMediaSources()
    for src in online_sources:
        if src and hasattr(src, "optOut"):
            src.optOut()


# ─── User queries / mutate ────────────────────────────────────────────────

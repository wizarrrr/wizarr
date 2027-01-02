from __future__ import annotations

import copy
import hashlib
import logging
import re
import secrets
import string
import threading
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import quote, urlencode

import requests
import structlog
from flask import has_request_context
from flask_babel import gettext

from app.extensions import db
from app.models import Invitation, Library, User
from app.services.invites import is_invite_valid
from app.services.media.utils import (
    StandardizedPermissions,
    library_name_selected,
    newest_first,
)

from .client_base import (
    NotConfirmedError,
    ProtectedAccountError,
    RestApiMixin,
    register_media_client,
)

if TYPE_CHECKING:
    from collections.abc import Collection

    from app.services.media.user_details import MediaUserDetails


def N_(message: str) -> str:
    """Mark *message* for the translation catalog. Return it as it is."""
    return message


_USERNAME_TAKEN = N_("This username is already taken. Choose another username.")
_NOT_CREATED = N_(
    "Your account could not be created. Contact the server administrator."
)


def _for_invitee(message: str) -> str:
    """Return *message* in the language of the request, or as it is.

    A join can run without a request (a script, a job). Then there is no
    language to translate to.
    """
    return gettext(message) if has_request_context() else message


class NavidromeUsernameTaken(ValueError):
    """Navidrome has an account with this username already."""


class NavidromeLoginError(ValueError):
    """Wizarr could not sign in to the native API of Navidrome.

    ``reason`` is ``"password"`` (Navidrome refused it), ``"limit"`` (too
    many logins), ``"not_admin"``, or ``"unavailable"`` (no usable answer
    from ``/auth/login``).
    """

    def __init__(self, message: str, reason: str = "unavailable"):
        super().__init__(message)
        self.reason = reason


@register_media_client("navidrome")
class NavidromeClient(RestApiMixin):
    """Navidrome wrapper.

    The read-only data (ping, libraries, now playing, cover art) comes from
    the Subsonic API. The users come from the native REST API of Navidrome,
    because Navidrome answers 501 to the Subsonic ``createUser``,
    ``updateUser`` and ``deleteUser``, and its ``getUsers`` returns only the
    account that makes the request. There is no fall back to Subsonic for
    the users.

    Wizarr stores the native id of a Navidrome user as its key
    (``User.token``). The id does not change when an administrator renames
    the user in Navidrome. A row from before this rule has the username as
    its key (``token == username``); the user sync changes it to the id.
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

    #: The tokens of the native API of this process, by (URL, password), each
    #: with the native id of the account. Navidrome limits the logins of one
    #: address (``AuthRequestLimit``: 5 in 20 seconds by default), so the
    #: clients share one token and do not log in for each call.
    _native_sessions: ClassVar[dict[tuple[str, str], tuple[str, str | None]]] = {}
    #: One login at a time for each key of ``_native_sessions``.
    _native_login_locks: ClassVar[dict[tuple[str, str], threading.Lock]] = {}
    _native_locks_guard: ClassVar[threading.Lock] = threading.Lock()
    #: For each key: the number of logins that ended, and the error of the
    #: last one when it failed. A caller that waited on the lock while a
    #: login ran gets its error (see ``_native_session``).
    _native_login_attempts: ClassVar[dict[tuple[str, str], int]] = {}
    _native_login_failures: ClassVar[dict[tuple[str, str], Exception]] = {}
    #: The token that this client uses.
    _native_token: str | None = None
    #: The native id of the account that Wizarr signs in with.
    _native_account_id: str | None = None
    #: Secrets in the body of the native API call that runs now.
    _request_secrets: Collection[str | None] = ()
    #: The passwords of the account that this client creates now.
    _create_secrets: Collection[str] = ()
    #: True after the note about the download flag is in the log.
    _download_flag_logged = False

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

    # ------------------------------------------------------------------
    # Native API
    # ------------------------------------------------------------------

    def _native_login(self) -> str:
        """Log in to the native API and return the token (a JWT).

        Navidrome: ``POST /auth/login`` (server/server.go, server/auth.go).
        """
        if not self.token:
            raise ValueError("API token (password) is required for Navidrome")

        try:
            response = self.post(
                "/auth/login",
                json={"username": self.ADMIN_USERNAME, "password": self.token},
                headers={"Content-Type": "application/json"},
            )
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", None)
            if status == 401:
                raise NavidromeLoginError(
                    "Navidrome refused the password of the account "
                    f"'{self.ADMIN_USERNAME}'. Enter the current password of this "
                    "account in the settings of this server in Wizarr.",
                    "password",
                ) from None
            if status == 429:
                # Navidrome: AuthRequestLimit, 5 logins in 20 seconds by default.
                raise NavidromeLoginError(
                    "Navidrome refused the sign-in of Wizarr: too many logins "
                    "from this address in a short time (HTTP 429). Try again "
                    "in one minute.",
                    "limit",
                ) from None
            raise NavidromeLoginError(
                "Wizarr could not sign in to Navidrome: POST /auth/login gave "
                f"HTTP {status}. Wizarr manages the users through /auth/login "
                "and /api of Navidrome. A reverse proxy that passes only /rest "
                "is not sufficient."
            ) from None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise NavidromeLoginError("Navidrome login returned an invalid answer")
        token = payload.get("token")
        # Do not put a token with other characters in a header: the error for
        # a bad header value contains the value.
        if not isinstance(token, str) or not self._NATIVE_TOKEN_RE.fullmatch(token):
            raise NavidromeLoginError("Navidrome login did not return a token")
        # Only an administrator can list and manage the users.
        if payload.get("isAdmin") is not True:
            raise NavidromeLoginError(
                f"The Navidrome account '{self.ADMIN_USERNAME}' is not an administrator",
                "not_admin",
            )
        account_id = payload.get("id")
        self._native_account_id = account_id if isinstance(account_id, str) else None
        return token

    def _native_request(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
        secrets_used: Collection[str | None] = (),
    ) -> requests.Response:
        """Call the native API as the account that Wizarr signs in with.

        Navidrome answers 401 when the token is no longer valid
        (server/auth.go, Authenticator). Then the client logs in again one
        time. A second 401 is raised.

        The password, the token and *secrets_used* are removed from the text
        of an error.
        """
        self._request_secrets = list(secrets_used)
        key = (self.url or "", self.token or "")
        try:
            for renewed in (False, True):
                session = self._native_session(key)
                token, self._native_account_id = session
                self._native_token = token
                try:
                    return self._request(
                        method,
                        path,
                        json=json,
                        params=params,
                        headers={"x-nd-authorization": f"Bearer {token}"},
                    )
                except requests.HTTPError as exc:
                    if renewed or getattr(exc.response, "status_code", None) != 401:
                        raise
                    # Forget this token only: another thread can have a new one.
                    if self._native_sessions.get(key) == session:
                        self._native_sessions.pop(key, None)
        except Exception as exc:
            self._redact_error(exc)
            raise
        finally:
            self._request_secrets = []
        raise RuntimeError("Navidrome: no answer")  # pragma: no cover

    def _native_session(self, key: tuple[str, str]) -> tuple[str, str | None]:
        """Return the shared token and account id for *key*, after a login if needed.

        One lock for each key: when several callers have no token at the
        same time, the first logs in and the others use its token. Without
        the lock, each of them logs in, and Navidrome refuses the logins
        over its limit.

        When that login fails (a wrong password, for example), the callers
        that waited for it get its error, and they do not log in one after
        the other. The error is not kept for later callers: a caller that
        comes after the login ended, as a retry does or a call after the
        admin corrects the password, logs in again.
        """
        session = self._native_sessions.get(key)
        if session is not None:
            return session
        with self._native_locks_guard:
            lock = self._native_login_locks.setdefault(key, threading.Lock())
            ended_before = self._native_login_attempts.get(key, 0)
        with lock:
            session = self._native_sessions.get(key)
            if session is not None:
                return session
            failure = self._native_login_failures.get(key)
            if failure is not None and (
                self._native_login_attempts.get(key, 0) != ended_before
            ):
                # A login ended while this caller waited, and it failed.
                raise self._copy_error(failure) from None
            try:
                session = (self._native_login(), self._native_account_id)
            except Exception as exc:
                self._redact_error(exc)
                self._native_login_failures[key] = exc
                raise
            else:
                self._native_login_failures.pop(key, None)
                self._native_sessions[key] = session
            finally:
                with self._native_locks_guard:
                    self._native_login_attempts[key] = (
                        self._native_login_attempts.get(key, 0) + 1
                    )
        return session

    @staticmethod
    def _copy_error(exc: Exception) -> Exception:
        """Return a new error with the type and text of *exc*.

        Each waiting caller raises its own error object: one error object
        that several threads raise at the same time gets their tracebacks
        mixed.
        """
        try:
            return copy.copy(exc)
        except Exception:  # an error type that cannot be copied
            return NavidromeLoginError(str(exc))

    def check_native_api(self) -> None:
        """Raise when this client cannot list the users of Navidrome.

        For the connection check. It uses the shared token, so a check of a
        saved server makes no login. One small request shows that the token
        is good and that the account is an administrator: Navidrome gives
        the user list only to an administrator (403 for the others).
        """
        self._native_request("GET", "/api/user", params={"_start": 0, "_end": 1})

    @classmethod
    def for_credentials(cls, url: str, token: str) -> NavidromeClient:
        """Return a client for a URL and a password, without a stored server."""
        client = cls.__new__(cls)
        client.url = url.rstrip("/")
        client.token = token
        return client

    def _redact_error(self, exc: Exception) -> None:
        """Also remove the password, the token and the secrets of the request."""
        super()._redact_error(exc)
        self._remove_secrets(
            exc,
            [
                getattr(self, "token", None),
                self._native_token,
                *self._request_secrets,
                *self._create_secrets,
            ],
        )

    def _native_users(self) -> list[dict]:
        """Return all users from the native API, or raise.

        Navidrome: ``GET /api/user`` (server/nativeapi/native_api.go). Without
        the ``_start`` and ``_end`` parameters there is no limit, so one
        answer has all users. ``X-Total-Count`` is the number of users.
        """
        response = self._native_request("GET", "/api/user")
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

    def _is_username_key(self, identifier: str) -> bool:
        """True when *identifier* is the key of a row from before the id rule.

        Such a row has ``token == username``. The user sync gives it the
        native id, so this is true only until the next sync.
        """
        server_id = getattr(self, "server_id", None)
        if server_id is None:
            return False
        return (
            db.session.query(User.id)
            .filter(
                User.server_id == server_id,
                User.token == identifier,
                User.username == identifier,
            )
            .first()
            is not None
        )

    def _native_user(self, identifier: str) -> dict | None:
        """Return the native record of the user with this stored key, or None.

        The key of a row is a native id. Only the key of a row from before
        the id rule is a username, and then only the exact username matches.
        A value is never tried as both: an account whose username is the id
        of another account must not match.
        """
        if self._is_username_key(identifier):
            return next(
                (u for u in self._native_users() if u["userName"] == identifier),
                None,
            )
        return self._native_user_by_id(identifier)

    def _native_user_by_id(self, native_id: str) -> dict | None:
        """Return the native record with this id, or None.

        Navidrome: ``GET /api/user/{id}`` gives 404 for an id that it does
        not have (deluan/rest, controller.go, Get).
        """
        try:
            response = self._native_request("GET", self._user_path({"id": native_id}))
        except requests.HTTPError as exc:
            if getattr(exc.response, "status_code", None) == 404:
                return None
            raise
        record = response.json()
        if (
            not isinstance(record, dict)
            or record.get("id") != native_id
            or not isinstance(record.get("userName"), str)
        ):
            raise ValueError("Navidrome returned an invalid user")
        return record

    def _put_native_user(
        self, record: dict, changes: dict[str, Any], password: str | None = None
    ) -> None:
        """Write *changes* and, when given, a new password to the user of *record*.

        Navidrome: ``PUT /api/user/{id}`` replaces the whole record
        (persistence/user_repository.go, Put): a field that the body does
        not have becomes empty, also ``createdAt``. So all fields of the
        current record go back with the change. The password changes only
        when the body has one.
        """
        # Never send back a secret that an answer could contain.
        body = {
            field: value
            for field, value in record.items()
            if field not in ("password", "currentPassword")
        }
        body.update(changes)
        if password:
            body["password"] = password
        self._native_request(
            "PUT", self._user_path(record), json=body, secrets_used=[password]
        )

    @staticmethod
    def _user_path(record: dict) -> str:
        """Return the native API path of the user of *record*."""
        native_id = record.get("id")
        if not isinstance(native_id, str) or not native_id:
            raise ValueError("Navidrome returned a user without an id")
        return f"/api/user/{quote(native_id, safe='')}"

    def _refuse_protected_account(self, record: dict, action: str) -> None:
        """Raise when Wizarr must not change or delete the user of *record*.

        Wizarr manages guests only. It never changes or deletes the account
        that it signs in with, or any other administrator, whoever made the
        account. A record that does not say ``isAdmin: false`` counts as an
        administrator.

        Navidrome signs in a username without regard to case
        (persistence/user_repository.go, FindByUsername), so the name is
        compared in the same way.
        """
        username = record["userName"]
        if (
            username.lower() == self.ADMIN_USERNAME.lower()
            or record.get("id") == self._native_account_id
        ):
            raise ProtectedAccountError(
                f"Wizarr does not {action} the Navidrome account '{username}': "
                "it is the account that Wizarr signs in with"
            )
        if record.get("isAdmin") is not False:
            raise ProtectedAccountError(
                f"Wizarr does not {action} the Navidrome account '{username}': "
                "it is an administrator"
            )

    def _native_libraries(self) -> dict[int, str] | None:
        """Return ``{library id: name}``, or None before multi-library support.

        Navidrome: ``GET /api/library`` (server/nativeapi/native_api.go),
        since v0.58.0. An older server has one library and no such route,
        so it answers 404.
        """
        try:
            response = self._native_request("GET", "/api/library")
        except requests.HTTPError as exc:
            if getattr(exc.response, "status_code", None) == 404:
                return None
            raise
        libraries = response.json()
        if not isinstance(libraries, list):
            raise ValueError("Navidrome returned an invalid library list")
        found: dict[int, str] = {}
        for library in libraries:
            library_id = library.get("id") if isinstance(library, dict) else None
            if not isinstance(library_id, int) or isinstance(library_id, bool):
                raise ValueError("Navidrome returned an invalid library list")
            found[library_id] = str(library.get("name") or "")
        return found

    def _libraries_to_set(
        self, library_ids: Collection[Any] | None
    ) -> list[int] | None:
        """Return the native library ids to give to a user, or None.

        None means "do not set the libraries": no ids were given, or the
        server has no multi-library support. An id that the server no longer
        has is left out. It is an error when no id is left: Navidrome does
        not accept a user without a library, and the default libraries are
        not the choice of the caller.
        """
        if library_ids is None:
            return None
        available = self._native_libraries()
        if available is None:
            logging.info(
                "Navidrome: this server has no library API (it is older than "
                "v0.58.0). It has one library, and each user gets it."
            )
            return None
        wanted = {int(i) for i in library_ids if str(i).isdigit()}
        found = sorted(wanted & set(available))
        if not found:
            raise ValueError(
                "Navidrome has none of the libraries to give to this user. "
                "Scan the libraries of this server in Wizarr."
            )
        return found

    def _set_native_libraries(self, record: dict, library_ids: list[int]) -> None:
        """Give the user of *record* exactly *library_ids*, or raise.

        Navidrome: ``PUT /api/user/{id}/library`` with ``libraryIds``
        (server/nativeapi/library.go). The answer is the new library list
        of the user.
        """
        response = self._native_request(
            "PUT",
            f"{self._user_path(record)}/library",
            json={"libraryIds": library_ids},
        )
        saved = response.json()
        saved_ids = (
            sorted(lib.get("id") for lib in saved if isinstance(lib, dict))
            if isinstance(saved, list)
            else None
        )
        if saved_ids != sorted(library_ids):
            raise ValueError("Navidrome did not set the libraries of the user")

    def _fetch_remote_users(self) -> dict[str, dict]:
        """Return all Navidrome users by native id, from the native API.

        Do not use the Subsonic ``getUsers`` here, not even when the native
        API fails. Navidrome returns only the calling account for it, and
        ``list_users`` would delete the stored row of each other user.
        """
        users: dict[str, dict] = {}
        names: set[str] = set()
        for native in self._native_users():
            native_id, username = native.get("id"), native["userName"]
            if not isinstance(native_id, str) or not native_id:
                raise ValueError("Navidrome returned a user without an id")
            if native_id in users or username in names:
                raise ValueError("Navidrome returned a user two times")
            names.add(username)
            # The hooks below read the field names of the Subsonic API.
            users[native_id] = {
                "id": native_id,
                "username": username,
                "email": native.get("email") or "",
                "adminRole": native.get("isAdmin") is True,
                "libraries": self._library_names(native),
            }
        return users

    @staticmethod
    def _library_names(native: dict) -> list[str] | None:
        """Return the library names of a native user. None is "all".

        An administrator has all libraries. A server before v0.58.0 has one
        library and gives no ``libraries`` field.
        """
        libraries = native.get("libraries")
        if native.get("isAdmin") is True or not isinstance(libraries, list):
            return None
        return [
            lib["name"]
            for lib in libraries
            if isinstance(lib, dict) and isinstance(lib.get("name"), str)
        ]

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

    def _prepare_user_match(
        self, known_users: list[User], remote_users: dict[str, dict]
    ) -> list[User]:
        """Give the rows from before the id rule the native id of their user.

        A row with ``token == username`` is a row from before the id rule:
        its key is a username. It matches the user with exactly that name,
        and never a user whose id is that name. A row whose name Navidrome
        no longer has is deleted here, so that the shared loop cannot match
        it to an id that has the same text.

        A user who is named with his own id has ``token == username`` too.
        While he keeps that name, his row matches him. After a rename the
        row goes, and the next steps add a new row without its expiry. The
        other choice, a match on the id, can give an expiry to a different
        account, which the expiry job then deletes.

        One id goes to one row. A row that has the id already keeps it.
        When several rows from before have the name, the id goes to the row
        with an expiry, then to a row with an invitation code or notes, then
        to the oldest. The other rows are deleted. All other fields of the
        row that gets the id stay. The username stays too, so an older
        Wizarr, which matches on the username, finds the row after a
        downgrade.
        """
        ids_by_name = {user["username"]: key for key, user in remote_users.items()}
        held = {row.token for row in known_users if row.token != row.username}
        candidates: dict[str, list[User]] = {}
        for row in known_users:
            if row.token != row.username:
                continue
            native_id = ids_by_name.get(row.username)
            if native_id is not None and native_id not in held:
                candidates.setdefault(native_id, []).append(row)

        winners: set[int] = set()
        for native_id, rows in candidates.items():
            winner = min(rows, key=self._row_of_before_rank)
            winner.token = native_id
            winners.add(id(winner))

        matched: list[User] = []
        for row in known_users:
            if row.token == row.username and id(row) not in winners:
                db.session.delete(row)
            else:
                matched.append(row)
        return matched

    @staticmethod
    def _row_of_before_rank(row: User) -> tuple:
        """Sort key: the row from before that gets the id comes first."""
        has_invitation = row.code not in (None, "", "empty") or bool(row.notes)
        created = row.created_at.replace(tzinfo=None) if row.created_at else None
        return (
            row.expires is None,
            not has_invitation,
            created is None,
            created.isoformat() if created else "",
            row.id or 0,
        )

    def _new_user_row(self, remote_user: dict) -> User:
        return User(
            username=remote_user["username"],
            token=remote_user["id"],
            email=remote_user.get("email", ""),
            code="empty",
        )

    def _apply_remote_user(
        self,
        user: User,
        remote_user: dict,
        context: Any,  # noqa: ARG002
    ) -> None:
        # An administrator can rename a user in Navidrome. The id stays.
        user.username = remote_user["username"]
        # Navidrome can have no e-mail for a user. Then keep the stored one.
        user.email = remote_user.get("email") or user.email

        # Use standardized permissions helper for consistency
        permissions = StandardizedPermissions.for_navidrome(remote_user)
        user.allow_downloads = permissions.allow_downloads
        user.allow_live_tv = permissions.allow_live_tv
        user.is_admin = permissions.is_admin
        user.set_accessible_libraries(remote_user.get("libraries"))

    def _log_download_flag(self) -> None:
        """Note one time that the download flag has no effect on Navidrome.

        Navidrome has no download setting for each user: the server option
        ``EnableDownloads`` applies to all users.
        """
        if not NavidromeClient._download_flag_logged:
            NavidromeClient._download_flag_logged = True
            logging.debug(
                "Navidrome has no download setting for each user. Wizarr "
                "accepts allow_downloads=False and does not enforce it."
            )

    def create_user(
        self,
        username: str,
        password: str,
        email: str,
        *,
        is_admin: bool = False,
        allow_downloads: bool = True,
        library_ids: Collection[Any] | None = None,
    ) -> str:
        """Create a user and return its native id, the key that Wizarr stores.

        *library_ids* are the Navidrome library ids to give to the user.
        ``None`` keeps the libraries that Navidrome gives to a new user (the
        libraries with "default for new users"). *allow_downloads* has no
        effect, see ``_log_download_flag``.

        Raises ``NavidromeUsernameTaken`` when Navidrome has the username.
        """
        if is_admin:
            raise ValueError("Wizarr does not create a Navidrome administrator")
        if not allow_downloads:
            self._log_download_flag()
        try:
            record = self._create_native_user(username, password, email, library_ids)
        except NavidromeUsernameTaken:
            logging.info("Navidrome: the username %s exists already", username)
            raise
        except Exception as exc:
            logging.error("Navidrome: failed to create user – %s", exc)
            raise
        return record["id"]

    def _create_native_user(
        self,
        username: str,
        password: str,
        email: str,
        library_ids: Collection[Any] | None,
    ) -> dict:
        """Create the account and return its native record (``id`` only).

        Navidrome: ``POST /api/user`` (persistence/user_repository.go, Save).
        The answer is ``{"id": ...}``. A username that exists gives 400 with
        ``ra.validation.unique``. Navidrome compares usernames without
        regard to case.

        The steps are in this order, so that an account which Wizarr could
        not finish is of no use to anyone:

        1. Create the account with a random password that nobody knows.
        2. Set the libraries. A new account has the default libraries of
           Navidrome, which can be more than the caller wants to give.
        3. Set the password of the invitee.

        A failure of step 2 or 3 deletes the account, by its id. When the
        answer to step 1 does not arrive, there is no id. Then Wizarr
        deletes nothing, because a delete by name could remove an account
        of another person, and logs the username for the admin.
        """
        first_password = secrets.token_urlsafe(32)
        # No error text of these steps may have one of the two passwords.
        self._create_secrets = [password, first_password]
        try:
            return self._create_native_steps(
                username, password, first_password, email, library_ids
            )
        finally:
            self._create_secrets = []

    def _create_native_steps(
        self,
        username: str,
        password: str,
        first_password: str,
        email: str,
        library_ids: Collection[Any] | None,
    ) -> dict:
        """The steps of ``_create_native_user``."""
        taken = username.lower()
        if any(user["userName"].lower() == taken for user in self._native_users()):
            raise NavidromeUsernameTaken(username)
        # All checks come before the account exists.
        wanted = self._libraries_to_set(library_ids)

        try:
            response = self._native_request(
                "POST",
                "/api/user",
                json={
                    "userName": username,
                    "name": username,
                    "email": email or "",
                    "password": first_password,
                    "isAdmin": False,
                },
                secrets_used=[first_password],
            )
        except requests.HTTPError as exc:
            if self._is_username_taken(exc):
                raise NavidromeUsernameTaken(username) from None
            status = getattr(exc.response, "status_code", None)
            if status is None or status >= 500:
                self._log_unknown_create(username, exc)
            raise
        except Exception as exc:
            # No answer: Navidrome can have made the account or not.
            self._log_unknown_create(username, exc)
            raise
        try:
            created = response.json()
        except ValueError:
            created = None
        native_id = created.get("id") if isinstance(created, dict) else None
        if not isinstance(native_id, str) or not native_id:
            error = ValueError("Navidrome did not return the id of the new user")
            self._log_unknown_create(username, error)
            raise error
        record = {"id": native_id, "userName": username}

        try:
            if wanted is not None:
                self._set_native_libraries(record, wanted)
            current = self._native_user_by_id(native_id)
            if current is None:
                raise LookupError(f"Navidrome has no user '{username}'")
            self._put_native_user(current, {}, password)
        except Exception:
            self._delete_new_account(record)
            raise
        return record

    @staticmethod
    def _log_unknown_create(username: str, exc: Exception) -> None:
        """Tell the admin that an account can exist that Wizarr does not know."""
        logging.error(
            "Navidrome: Wizarr got no usable answer to the create of the "
            "account '%s' (%s), so it does not know the id of the account "
            "and deletes nothing. Check in Navidrome if '%s' exists. If it "
            "does, and the Users page of Wizarr does not show it after a "
            "sync with an invitation, delete it: nobody knows its password.",
            username,
            exc,
            username,
        )

    @staticmethod
    def _is_username_taken(exc: requests.HTTPError) -> bool:
        """True for the 400 that Navidrome gives for a username that exists."""
        response = exc.response
        if response is None or response.status_code != 400:
            return False
        try:
            errors = response.json().get("errors")
        except (ValueError, AttributeError):
            return False
        return (
            isinstance(errors, dict)
            and errors.get("userName") == "ra.validation.unique"
        )

    def delete_new_account(self, native_id: str, username: str) -> None:
        """Delete an account that ``create_invited_user`` made a moment ago.

        For a caller that could not store the row of the account. A failed
        delete is logged for the admin and not raised.
        """
        self._delete_new_account({"id": native_id, "userName": username})

    def _delete_new_account(self, record: dict) -> None:
        """Delete the account that this client created a moment ago.

        The delete is by the id from the create answer, never by name, so
        it cannot remove an account that was there before.
        """
        try:
            self._native_request("DELETE", self._user_path(record))
        except Exception as exc:
            logging.error(
                "Navidrome: Wizarr created the account '%s', could not finish "
                "it, and could not delete it (%s). Delete it in Navidrome.",
                record["userName"],
                exc,
            )

    def _invite_library_ids(self, invitation: Invitation | None) -> list[str] | None:
        """Return the Navidrome library ids that *invitation* gives.

        - The invitation has libraries of this server: those.
        - It has none: all libraries of this server that are enabled in
          Wizarr, as for the other servers.
        - Wizarr knows libraries of this server and all are disabled: an
          error. The default libraries of Navidrome are not a choice of the
          admin, so they are never the answer here.
        - Wizarr knows no library of this server (no scan yet): None, which
          keeps the default libraries of Navidrome, with a warning.
        """
        server_id = getattr(self, "server_id", None)
        chosen = [
            lib.external_id
            for lib in (getattr(invitation, "libraries", None) or [])
            if lib.server_id == server_id
        ]
        if chosen:
            return chosen

        known = Library.query.filter_by(server_id=server_id).all()
        if not known:
            logging.warning(
                "Navidrome: Wizarr knows no library of this server, so the new "
                "user gets the libraries that Navidrome gives to a new user. "
                "Scan the libraries of this server in Wizarr."
            )
            return None
        enabled = [lib.external_id for lib in known if lib.enabled]
        if not enabled:
            raise ValueError(
                "All libraries of this Navidrome server are disabled in Wizarr, "
                "so the invitation gives no library. Enable a library of this "
                "server, or select libraries in the invitation."
            )
        return enabled

    def create_invited_user(
        self, username: str, password: str, email: str, invitation: Invitation | None
    ) -> str:
        """Create the account of an invitee, with the libraries of the invitation.

        Returns the native id, the key that Wizarr stores.
        """
        return self.create_user(
            username,
            password,
            email,
            allow_downloads=bool(getattr(invitation, "allow_downloads", False)),
            library_ids=self._invite_library_ids(invitation),
        )

    def update_user(self, user_id: str, payload: dict[str, Any]):
        """Change the ``email``, ``name`` or ``password`` of a user.

        The current record is read first, and all its fields go back with
        the change (see ``_put_native_user``).
        """
        if "is_admin" in payload:
            raise ValueError(
                "Wizarr does not change the admin flag of a Navidrome user"
            )
        if payload.get("allow_downloads") is False:
            self._log_download_flag()
        password = payload.get("password") or None
        try:
            record = self._native_user(user_id)
            if record is None:
                raise LookupError(f"Navidrome has no user '{user_id}'")
            self._refuse_protected_account(record, "change")

            self._put_native_user(
                record,
                {
                    field: payload[field]
                    for field in ("email", "name")
                    if field in payload
                },
                password,
            )
        except Exception as exc:
            logging.error("Navidrome: failed to update user %s – %s", user_id, exc)
            raise

    def reset_password(self, user_identifier: str, new_password: str) -> bool:
        """Set a new password for a user. An administrator is refused."""
        if not new_password:
            # An update without a password changes nothing and succeeds.
            return False
        try:
            self.update_user(user_identifier, {"password": new_password})
        except Exception:
            return False  # update_user logged the reason
        return True

    def update_user_libraries(
        self, _user_identifier: str, _library_names: list[str] | None
    ) -> bool:
        """Set the libraries of a user. ``None`` gives all enabled libraries.

        Returns False when the libraries were not set, for example on a
        server before v0.58.0.
        """
        try:
            record = self._native_user(_user_identifier)
            if record is None:
                raise LookupError(f"Navidrome has no user '{_user_identifier}'")
            self._refuse_protected_account(record, "change")

            query = Library.query.filter_by(server_id=getattr(self, "server_id", None))
            if _library_names is None:
                query = query.filter_by(enabled=True)
            else:
                query = query.filter(Library.name.in_(_library_names))
            wanted = self._libraries_to_set([lib.external_id for lib in query])
            if wanted is None:
                return False
            self._set_native_libraries(record, wanted)
            return True
        except Exception as exc:
            logging.error(
                "Navidrome: failed to update the libraries of %s – %s",
                _user_identifier,
                exc,
            )
            return False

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

    def delete_user(self, user_id: str):
        """Delete a user permanently from Navidrome.

        Navidrome: ``DELETE /api/user/{id}`` (persistence/user_repository.go,
        Delete). A user that Navidrome no longer has is not an error. The
        user list decides that: a reverse proxy also answers 404 when
        Navidrome is down.
        """
        try:
            record = self._native_user(user_id)
            if record is None:
                # The lookup of a username key used the user list already.
                if not self._is_username_key(user_id):
                    self._require_not_listed(user_id)
                logging.info("Navidrome: no user %s on the server to delete", user_id)
                self.account_was_gone = True
                return
            self._refuse_protected_account(record, "delete")
            try:
                self._native_request("DELETE", self._user_path(record))
            except requests.HTTPError as exc:
                # Another request deleted the user after the lookup.
                if getattr(exc.response, "status_code", None) != 404:
                    raise
                self._require_not_listed(record["id"])
                self.account_was_gone = True
        except Exception as exc:
            logging.error("Navidrome: failed to delete user %s – %s", user_id, exc)
            raise

    def _require_not_listed(self, user_id: str) -> None:
        """Raise unless the complete user list does not have this id."""
        if user_id in self._complete_user_list():
            raise NotConfirmedError(
                f"404 for the Navidrome user '{user_id}', but it is on the user list"
            )

    def get_user(self, user_id: str):
        """Get user info in legacy format for backward compatibility."""
        details = self.get_user_details(user_id)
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
        from app.services.media.user_details import UserLibraryAccess
        from app.services.media.utils import (
            LibraryAccessHelper,
            create_standardized_user_details,
        )

        key = str(user_identifier)
        raw_user = self._native_user(key)
        if raw_user is None:
            raise LookupError(f"Navidrome has no user '{key}'")

        # Extract standardized permissions using shared utility
        permissions = StandardizedPermissions.for_navidrome(raw_user)

        if self._library_names(raw_user) is None:
            library_access = LibraryAccessHelper.create_full_access()
        else:
            library_access = [
                UserLibraryAccess(
                    library_id=str(lib.get("id")),
                    library_name=str(lib.get("name") or ""),
                    has_access=True,
                )
                for lib in raw_user["libraries"]
                if isinstance(lib, dict)
            ]

        return create_standardized_user_details(
            user_id=key,
            username=raw_user["userName"],
            email=raw_user.get("email"),
            permissions=permissions,
            library_access=library_access,
            created_at=self._parse_native_time(raw_user.get("createdAt")),
            last_active=self._parse_native_time(
                raw_user.get("lastAccessAt") or raw_user.get("lastLoginAt")
            ),
            is_enabled=True,  # Navidrome doesn't have disabled users concept
        )

    @staticmethod
    def _parse_native_time(value: Any) -> datetime | None:
        """Parse a timestamp of the native API. None when there is none."""
        if not isinstance(value, str) or value.startswith("0001-"):
            return None
        try:
            # Navidrome can give nine digits for the fraction of a second.
            return datetime.fromisoformat(
                re.sub(r"(\.\d{6})\d+", r"\1", value.replace("Z", "+00:00"))
            )
        except ValueError:
            return None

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
            self._same_name_or_email(username, email),
            User.server_id == server_id,
        ).first()
        if existing:
            return False, "User or e-mail already exists."

        inv = Invitation.query.filter_by(code=code).first()
        try:
            record = self._create_invited_account(username, password, email, inv)
        except NavidromeUsernameTaken:
            return False, _for_invitee(_USERNAME_TAKEN)
        except Exception as exc:
            # The reason is for the admin. The invitee gets no detail of it.
            logging.error("Navidrome join failed: %s", exc)
            db.session.rollback()
            return False, _for_invitee(_NOT_CREATED)

        try:
            # Calculate expiry
            from app.services.expiry import calculate_user_expiry

            expires = calculate_user_expiry(inv, server_id) if inv else None

            # Store locally. The key is the native id, as in the user sync.
            self.store_joined_user(
                {
                    "token": record["id"],
                    "username": username,
                    "email": email,
                    "code": code,
                    "expires": expires,
                    "server_id": server_id,
                    "is_admin": False,
                    # Navidrome has no download setting for each user.
                    "allow_downloads": True,
                }
            )
            db.session.commit()
        except Exception as exc:
            logging.error("Navidrome join failed after the account was made: %s", exc)
            db.session.rollback()
            # No row in Wizarr means no expiry: do not keep the account.
            self._delete_new_account(record)
            return False, _for_invitee(_NOT_CREATED)

        return True, ""

    def _create_invited_account(
        self, username: str, password: str, email: str, invitation: Invitation | None
    ) -> dict:
        """As ``create_invited_user``, but return the native record."""
        if not bool(getattr(invitation, "allow_downloads", False)):
            self._log_download_flag()
        try:
            return self._create_native_user(
                username, password, email, self._invite_library_ids(invitation)
            )
        except NavidromeUsernameTaken:
            logging.info("Navidrome: the username %s exists already", username)
            raise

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
            "transcoding_info": {"is_transcoding": False, "direct_play": True},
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
                # The Subsonic getUsers returns only the calling account.
                total_users = len(self._native_users())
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

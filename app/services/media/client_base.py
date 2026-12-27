#
# Media client abstraction & registry
# ----------------------------------
# Historically Wizarr stored the admin media-server credentials (URL & API key)
# in the generic Settings table.  We migrated these credentials to the new
# `MediaServer` table so Wizarr can manage several servers at once.  The base
# MediaClient now prefers to read credentials from a `MediaServer` row and only
# falls back to legacy Settings keys when no matching MediaServer exists (e.g.
# fresh installs that haven't yet completed the migration).

from __future__ import annotations

import datetime
import logging
import os
import re
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Collection
from http.cookiejar import DefaultCookiePolicy
from typing import TYPE_CHECKING, Any

import requests
from sqlalchemy import ColumnElement, or_

from app.extensions import db
from app.models import MediaServer, Settings, User
from app.services import left_out_accounts, outbound
from app.services.email import send_user_lifecycle_email
from app.services.notifications import notify

if TYPE_CHECKING:
    from collections.abc import Collection

    from app.services.media.user_details import MediaUserDetails

# ---------------------------------------------------------------------------
# Shared HTTP session
# ---------------------------------------------------------------------------

# Timeout as (connect, read) seconds. The short connect timeout makes an
# offline host fail fast. The long read timeout keeps slow calls (for example
# a large user list) working.
DEFAULT_TIMEOUT: tuple[float, float] = (5, 60)

# Number of hosts that keep a pool, and number of kept connections per host.
_POOL_HOSTS = 32
_POOL_CONNECTIONS_PER_HOST = 16

_http_session: requests.Session | None = None
_http_session_pid: int | None = None
_http_session_lock = threading.Lock()


def get_http_session() -> requests.Session:
    """Return the process-wide pooled ``requests.Session`` for outbound calls.

    We use one module Session with a mounted HTTPAdapter, not one Session per
    thread. The now-playing, health and library-scan calls run in short-lived
    worker threads, so a per-thread Session would open new connections on each
    call. The urllib3 pool in the adapter is thread-safe, so all threads can
    share it.

    The Session refuses all cookies. Before, each call used a new Session, so
    no cookie went from one call to the next. This keeps that behavior and
    prevents cookies from one server going to another.

    The Session applies the checks of ``outbound.guarded_session``: it does
    not connect to link-local or cloud metadata addresses, and it does not
    follow a redirect to another host or port.

    The Session is made again after a fork, so that a gunicorn worker never
    uses sockets that its parent process opened.
    """
    global _http_session, _http_session_pid

    pid = os.getpid()
    session = _http_session
    if session is not None and _http_session_pid == pid:
        return session

    with _http_session_lock:
        if _http_session is None or _http_session_pid != pid:
            new_session = outbound.guarded_session(
                pool_connections=_POOL_HOSTS,
                pool_maxsize=_POOL_CONNECTIONS_PER_HOST,
            )
            new_session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
            _http_session = new_session
            _http_session_pid = pid
        return _http_session


# ---------------------------------------------------------------------------
# Registry helpers
# ---------------------------------------------------------------------------

# Holds mapping of server_type -> MediaClient subclass
CLIENTS: dict[str, type[MediaClient]] = {}

# The one e-mail check every client and the join flow use.
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def register_media_client(name: str):
    """Decorator to register a MediaClient under a given *server_type* name.

    We additionally annotate the class with the attribute ``_server_type`` so
    instances can later resolve the corresponding ``MediaServer`` row without
    external knowledge.
    """

    def decorator(cls):
        cls._server_type = name  # type: ignore
        CLIENTS[name] = cls
        return cls

    return decorator


class NotConfirmedError(RuntimeError):
    """The server did not confirm that it deleted the account.

    It has no ``response``, so a caller does not read a 404 behind it as
    "the account is gone". The error of the request is the ``__cause__``.
    """


class ProtectedAccountError(ValueError):
    """Wizarr manages guests only: it does not touch this account."""


def _traceback_worth_logging(exc: Exception) -> bool:
    """Return True if a failed user sync should log its traceback.

    A connection or HTTP error (an ``OSError``, which includes all
    ``requests`` errors) was already logged on one line where it happened,
    with the URLs redacted. Its traceback adds nothing on every sync, and
    its chained errors can show the URLs again. Anything else, like a
    missing field or an unexpected payload, is likely a bug, and the
    traceback shows where.
    """
    return not isinstance(exc, OSError)


# ---------------------------------------------------------------------------
# Base class
# ---------------------------------------------------------------------------


def lock_user_rows(server_id: int) -> None:
    """Take the database write lock, for the user rows of one server.

    The user sync and a join both read the rows and then write. Without a
    lock, the other one can write between the read and the write. So each of
    them calls this first and reads after it. The statement changes nothing,
    but it is a write: SQLite gives the write lock to one connection only, of
    all threads and all processes, until the commit or the rollback. A
    different database locks the server row.
    """
    servers = MediaServer.__table__
    db.session.execute(
        servers.update().where(servers.c.id == server_id).values(name=servers.c.name)
    )


def store_joined_user(user_kwargs: dict, key_column: str = "token") -> User:
    """Store the row of an account that a join made, and return the row.

    ``key_column`` is the ``_user_key`` of the client of the server.

    A user sync can find the new account before the join stores its row.
    Then the sync has added a row for it, with no invitation code and no
    expiry. A second row would be a duplicate, so this gives the values of
    the join to the row of the sync. The id of the row stays. The row gets
    the values of a new row for ``is_disabled`` and ``created_at``: the
    account is new and enabled, and the expiry job skips a disabled row.

    This takes the database write lock (``lock_user_rows``). The caller
    commits immediately after this call, and makes no remote call between
    the two: all other writers wait until the commit.
    """
    server_id = user_kwargs.get("server_id")
    key = user_kwargs.get(key_column)
    row = None
    if server_id and key:
        lock_user_rows(server_id)
        # Who joins with an invitation is in Wizarr again.
        left_out = left_out_accounts.discard(server_id, [key])
        if left_out.get(key, {}).get("ldap_user"):
            user_kwargs = {**user_kwargs, "is_ldap_user": True}
        row = (
            User.query.filter_by(server_id=server_id, **{key_column: key})
            .order_by(User.id)
            .first()
        )
    if row is None:
        row = User(**user_kwargs)
        db.session.add(row)
    else:
        as_new = {
            "is_disabled": False,
            "created_at": datetime.datetime.now(datetime.UTC),
        }
        for name, value in {**as_new, **user_kwargs}.items():
            setattr(row, name, value)
    return row


class MediaClient(ABC):
    """Common helper wrapper around third-party media-server SDKs.

    On initialisation we attempt the following resolution order for
    ``url`` and ``token``:

    1. *Explicit* ``media_server`` row, if provided.
    2. First ``MediaServer`` record with a ``server_type`` matching the class.
    3. Legacy ``Settings`` keys (``server_url`` / ``api_key``) for backwards
       compatibility – these will be removed in a future release.
    """

    @classmethod
    def check_connection(cls, url: str, token: str) -> tuple[bool, str]:  # noqa: ARG003
        """Check that a server of this type answers at ``url`` with ``token``.

        Used when a server is created or edited. Clients override this; the
        default refuses, so a client without a check can never be saved by
        accident against a server it cannot talk to.
        """
        name = getattr(cls, "_server_type", cls.__name__)
        return False, f"No connection check is implemented for server type '{name}'"

    url: str | None
    token: str | None

    # Timeout for outbound calls, as (connect, read) seconds or one number.
    # Set it on an instance to use shorter timeouts, for example for health
    # checks and now-playing polls. A class attribute, so that clients made
    # with ``__new__`` (as in tests) also have it.
    timeout: float | tuple[float, float] = DEFAULT_TIMEOUT

    # Number of failed remote calls of this instance. ``list_users()``
    # catches a remote error and returns the stored users. The user sync
    # throttle reads this value, so that it does not count such a call as a
    # successful sync.
    remote_errors: int = 0

    # True when a server of this type refuses an account without an e-mail.
    # Then the join form always asks for it (``app.services.join_email``).
    needs_email: bool = False

    # True when a server of this type refuses a password without a special
    # character. Then Wizarr asks for one (``app.services.password_rules``).
    password_needs_special: bool = False

    # NOTE: keep *url_key* & *token_key* keyword arguments so older subclass
    # calls (e.g. super().__init__(url_key="server_url")) continue to work.

    def __init__(
        self,
        media_server: MediaServer | None = None,
        *,
        url_key: str = "server_url",
        token_key: str = "api_key",  # noqa: S107  # Parameter name, not actual password
    ) -> None:
        # ------------------------------------------------------------------
        # 1. Direct MediaServer row supplied
        # ------------------------------------------------------------------
        if media_server is not None:
            self._attach_server_row(media_server)
            return

        # ------------------------------------------------------------------
        # 2. Lookup matching MediaServer by server_type (if available)
        # ------------------------------------------------------------------
        server_type = getattr(self.__class__, "_server_type", None)
        if server_type:
            row = (
                db.session.query(MediaServer).filter_by(server_type=server_type).first()
            )
            if row is not None:
                self._attach_server_row(row)
                return

        # ------------------------------------------------------------------
        # 3. Legacy Settings fallback
        # ------------------------------------------------------------------
        # When falling back we *do not* set ``server_row`` nor ``server_id`` –
        # callers relying on those attributes should migrate to supply a
        # MediaServer.

        self.url = db.session.query(Settings.value).filter_by(key=url_key).scalar()
        self.token = db.session.query(Settings.value).filter_by(key=token_key).scalar()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _attach_server_row(self, row: MediaServer) -> None:
        """Populate instance attributes from a MediaServer row."""
        self.server_row: MediaServer = row
        self.server_id: int = row.id  # type: ignore
        self.url = row.url  # type: ignore
        self.token = row.api_key  # type: ignore

    def _skip_prune_on_empty_remote(
        self, remote_is_empty: bool, known_users: list[User]
    ) -> bool:
        """Return True when an empty remote user set must NOT prune local users.

        ``list_users`` runs automatically when the Users page loads. A
        successful fetch that yields no users is far more likely to be a
        transient upstream condition or an identity/filter mismatch than the
        admin genuinely removing everyone, so pruning here would silently delete
        every local user (and cascade to their activity sessions) with no
        confirmation. When this returns True the caller should return its
        existing users unchanged; explicit deletion from the UI is unaffected.
        """
        if remote_is_empty and known_users:
            logging.warning(
                "%s returned no users for server_id=%s but %d are known locally; "
                "skipping prune to avoid deleting them.",
                type(self).__name__,
                getattr(self, "server_id", None),
                len(known_users),
            )
            return True
        return False

    # ------------------------------------------------------------------
    # User sync
    # ------------------------------------------------------------------

    # The ``User`` column that holds the keys of ``_fetch_remote_users``.
    # Most servers store their own user id in ``token``.
    _user_key: str = "token"

    def _get_server_users(self) -> list[User]:
        """Return the stored users of this server."""
        server_id = getattr(self, "server_id", None)
        return db.session.query(User).filter(User.server_id == server_id).all()

    def store_joined_user(self, user_kwargs: dict) -> User:
        """Store the row of an account that a join made, and return the row.

        See the function ``store_joined_user``. The caller commits
        immediately after this call, with no remote call between the two.
        """
        return store_joined_user(user_kwargs, self._user_key)

    def list_users(self) -> list[User]:
        """Sync the users of this server to the database and return them.

        The steps are the same for every server type, so they are here and
        not in the backends. A backend gives only the hooks below. It has no
        fetch, prune and upsert loop of its own, and so it cannot leave out
        one of these rules:

        - All remote calls come before the first database write. SQLite
          keeps its write lock from the first write until the commit, so a
          slow server would block all other writers.
        - When the fetch fails, the stored users stay as they are. The call
          counts as a remote error, so the sync throttle tries again.
        - An empty result never prunes (``_skip_prune_on_empty_remote``).
        - Only a row that was stored before the fetch can be pruned: its
          id, its key and its creation time are the ones that were read
          before the fetch. A join can store its row while the fetch runs,
          and the fetched list does not have that account yet. SQLite can
          give that row the id of a row that was deleted during the fetch.
          The next sync decides about that row.
        - The rows that can be pruned are decided one time, before the
          backend is asked which of them to keep.
        - A backend can keep a row that the server does not list
          (``_keys_not_to_prune``, ``_prune_min_age``). When that check
          fails, this sync prunes nothing. The fetch was good, so this is
          not a remote error: the sync throttle applies.
        - The first write is ``lock_user_rows``. The rows are read after
          it, so a join cannot add a row between the read and the commit.
          A join that comes later finds the row of the sync
          (``store_joined_user``).
        - An account that the admin removed from Wizarr only gets no row
          (``left_out_accounts``).
        - A database error rolls back the whole sync.

        Do not override this method in a backend. A test in
        ``tests/test_user_sync_template.py`` fails for a registered client
        that does.
        """
        server_id = getattr(self, "server_id", None)
        if not server_id:
            # Legacy Settings fallback: there is no server row to sync to.
            return []

        name = type(self).__name__
        # Columns only: a row that is loaded here is not read again later.
        rows_before_fetch = (
            db.session.query(User.id, getattr(User, self._user_key), User.created_at)
            .filter(User.server_id == server_id)
            .all()
        )
        try:
            remote_users = self._fetch_remote_users()
        except Exception as exc:
            logging.warning(
                "%s: failed to list users: %s",
                name,
                exc,
                exc_info=_traceback_worth_logging(exc),
            )
            self.remote_errors += 1
            return self._get_server_users()

        if not remote_users:
            known_users = self._get_server_users()
            if self._skip_prune_on_empty_remote(True, known_users):
                return known_users

        try:
            context = self._user_sync_context(remote_users)
        except Exception as exc:
            logging.warning(
                "%s: failed to prepare the user sync: %s",
                name,
                exc,
                exc_info=_traceback_worth_logging(exc),
            )
            self.remote_errors += 1
            return self._get_server_users()

        # Decide here, one time, which rows can be pruned. A second test of
        # the age after the check below would give a different answer for a
        # row that got old enough in that time, and the backend was not
        # asked about that row.
        prunable = {
            row_id: (key, created_at)
            for row_id, key, created_at in rows_before_fetch
            if key not in remote_users and not self._too_new_to_prune(created_at)
        }
        # Ask the backend only when a row can be pruned: a sync where all
        # rows are on the list makes no extra remote call.
        can_prune = True
        kept_keys: Collection[str] = ()
        not_listed = {key for key, _ in prunable.values()}
        # The same question for a left out account: is it gone, or can the
        # server only not list it now? An empty list says nothing.
        left_out_not_listed = (
            left_out_accounts.entries(server_id).keys() - remote_users.keys()
            if remote_users
            else set()
        )
        not_listed |= left_out_not_listed
        if not_listed:
            try:
                kept_keys = self._keys_not_to_prune(not_listed)
            except Exception as exc:
                logging.warning(
                    "%s: failed to check the users to prune: %s. "
                    "This sync deletes no user.",
                    name,
                    exc,
                    exc_info=_traceback_worth_logging(exc),
                )
                can_prune = False

        try:
            lock_user_rows(server_id)
            # Read this before the first change of a row. A query writes the
            # changes so far (autoflush), and then SQLite can give a new row
            # the id of a row that is deleted here.
            left_out = left_out_accounts.entries(server_id)
            known_users = self._get_server_users()
            # A row with an id from before the fetch and a different key is
            # a new row. A join that took the row gave it a new creation
            # time. Compare here: the next step can change a key.
            to_prune = {
                row.id
                for row in known_users
                if can_prune
                and prunable.get(row.id)
                == (getattr(row, self._user_key), row.created_at)
                and getattr(row, self._user_key) not in kept_keys
            }
            known_users = self._prepare_user_match(known_users, remote_users)

            # Use the rows that are already loaded, not one query for each
            # remote user. The rows are of this server only, so a user with
            # the same key on another server does not match.
            synced_users: list[User] = []
            for row in known_users:
                key = getattr(row, self._user_key)
                if key in remote_users:
                    synced_users.append(row)
                elif row.id in to_prune:
                    db.session.delete(row)

            known_keys = {getattr(row, self._user_key) for row in synced_users}
            for key, remote_user in remote_users.items():
                if key not in known_keys and (
                    key not in left_out or left_out[key].get("add_again")
                ):
                    row = self._new_user_row(remote_user)
                    setattr(row, self._user_key, key)
                    row.server_id = server_id
                    db.session.add(row)
                    synced_users.append(row)

            for row in synced_users:
                key = getattr(row, self._user_key)
                self._apply_remote_user(row, remote_users[key], context)
                if left_out.get(key, {}).get("ldap_user"):
                    row.is_ldap_user = True

            # A left out account that has a row is in Wizarr (it joined or was
            # added again). One that the server does not list is gone, except
            # when the backend keeps its key.
            no_longer = left_out.keys() & {
                getattr(row, self._user_key) for row in synced_users
            }
            if can_prune:
                no_longer |= left_out_not_listed.difference(kept_keys)
            if no_longer:
                with db.session.no_autoflush:
                    left_out_accounts.discard(server_id, no_longer)

            db.session.commit()
            logging.info("%s: synced %d users to the database", name, len(remote_users))
        except Exception as exc:
            logging.error(
                "%s: failed to store the synced users: %s", name, exc, exc_info=True
            )
            db.session.rollback()
            # Not a successful sync: the throttle must try again.
            self.remote_errors += 1

        return self._get_server_users()

    @abstractmethod
    def _fetch_remote_users(self) -> dict[str, Any]:
        """Return all users of the server as ``{key: remote user}``.

        A key is the value of the ``_user_key`` column of the matching
        ``User`` row, with the same type as the column (a string).

        Return the complete list or raise. ``list_users`` deletes each stored
        user whose key is not in the result, so a partial result (one page
        that failed, a payload with an unexpected form) must be an exception
        and not a shorter dict. Make all remote calls here or in
        ``_user_sync_context``. No database write is open at that time.
        """
        raise NotImplementedError

    @abstractmethod
    def _new_user_row(self, remote_user: Any) -> User:
        """Return a new, unsaved ``User`` for a remote user that has no row.

        ``list_users`` sets the ``_user_key`` column and ``server_id`` and
        adds the row to the session. ``_apply_remote_user`` runs for the new
        row too.
        """
        raise NotImplementedError

    def _prepare_user_match(
        self,
        known_users: list[User],
        remote_users: dict[str, Any],  # noqa: ARG002
    ) -> list[User]:
        """Return the stored rows that ``list_users`` matches on their key.

        Optional. For a backend whose key changed: give a row with a key of
        the old form its new key here. A row that must not match on its key
        is left out of the result and deleted here. The changes are part of
        the sync transaction. Make no remote call here. The list can have a
        row that a join stored during the fetch: do not delete a row only
        because the server does not have its key.
        """
        return known_users

    # ``list_users`` does not prune a row that is newer than this. For a
    # backend whose join stores the row before the server has the account.
    # A row with no ``created_at`` is old.
    _prune_min_age: datetime.timedelta | None = None

    def _too_new_to_prune(self, created_at: datetime.datetime | None) -> bool:
        if self._prune_min_age is None or created_at is None:
            return False
        # The column has no time zone. All writers store UTC.
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=datetime.UTC)
        return datetime.datetime.now(datetime.UTC) - created_at < self._prune_min_age

    def _keys_not_to_prune(self, keys: set[str]) -> Collection[str]:  # noqa: ARG002
        """Return the keys of ``keys`` whose rows ``list_users`` must keep.

        Optional. ``keys`` are the keys of stored rows and of left out
        accounts (``left_out_accounts``) that the server does not list, so
        ``list_users`` is about to delete these rows and entries. It calls
        this only when there is such a row, after the other remote calls
        and before the first database write. A remote call is permitted
        here. Raise when the answer is not known: then the sync deletes no
        row. It does not count as a remote error.
        """
        return ()

    def _user_sync_context(self, remote_users: dict[str, Any]) -> Any:  # noqa: ARG002
        """Return data that ``_apply_remote_user`` needs for all users.

        Optional. It runs one time, after the fetch and before the first
        database write, so this is the place for one more remote call or for
        a query that must not run again for each user.
        """
        return None

    @abstractmethod
    def _apply_remote_user(self, user: User, remote_user: Any, context: Any) -> None:
        """Copy the remote state (name, permissions, libraries) to ``user``.

        It runs for each stored and each new user that is on the server.
        Make no remote call here: a database write is open.
        """
        raise NotImplementedError

    def generate_image_proxy_url(self, image_url: str) -> str:
        """
        Generate a secure proxy URL for an image.

        Args:
            image_url: The raw image URL from the media server

        Returns:
            Secure proxy URL with opaque token: /image-proxy?token=xxx
        """
        from urllib.parse import quote_plus

        from app.services.image_proxy import ImageProxyService

        # Generate opaque token for this URL
        token = ImageProxyService.generate_token(image_url, server_id=self.server_id)

        # Return proxy URL with token
        return f"/image-proxy?token={quote_plus(token)}"

    @staticmethod
    def _same_name_or_email(username: str, email: str) -> ColumnElement[bool]:
        """Match the users that have this username or this e-mail.

        The e-mail counts only when the guest gave one: two guests without
        an e-mail are not one person.
        """
        if not email:
            return User.username == username
        return or_(User.username == username, User.email == email)

    def _create_user_with_identity_linking(self, user_kwargs: dict) -> User:
        """Create a User record with intelligent identity linking based on invitation type.

        This helper implements the correct identity linking logic:

        - **Limited invitations**: Always link users with the same code (same person across servers)
        - **Unlimited invitations**: Only link users with same code AND same email (same person across servers)
        - **Invitations for a number of people**: Only link the accounts that one person got from this invitation

        This prevents the bug where different people using the same unlimited invite
        would get incorrectly linked, while still allowing the same person to be
        properly linked across multiple servers.

        Args:
            user_kwargs: Dictionary of User model attributes

        Returns:
            User: The created User record with identity_id set if applicable
        """
        code = user_kwargs.get("code")
        email = user_kwargs.get("email")

        # Check if this is part of a multi-server invitation
        if code:
            from app.models import Invitation

            invitation = Invitation.query.filter_by(code=code).first()

            if invitation:
                if invitation.max_people:
                    # Only the accounts that this person got from this invitation.
                    from app.services.invites import accounts_of_guest

                    existing_user = User.query.filter(
                        User.id.in_(accounts_of_guest(invitation)),
                        User.identity_id.is_not(None),
                    ).first()
                    if existing_user:
                        user_kwargs["identity_id"] = existing_user.identity_id
                elif not invitation.unlimited:
                    # LIMITED invites: Always link users with same code (same person across servers)
                    existing_user = User.query.filter_by(code=code).first()
                    if existing_user and existing_user.identity_id:
                        user_kwargs["identity_id"] = existing_user.identity_id
                # UNLIMITED invites: Only link if same email (same person across servers)
                # Different emails = different people, should remain separate
                elif email and EMAIL_RE.fullmatch(email):
                    existing_user = User.query.filter_by(code=code, email=email).first()
                    if existing_user and existing_user.identity_id:
                        user_kwargs["identity_id"] = existing_user.identity_id

        # Clean up any expired user records for this email address
        if email:
            from app.services.expiry import cleanup_expired_user_by_email

            cleanup_expired_user_by_email(email)

        return self.store_joined_user(user_kwargs)

    @abstractmethod
    def libraries(self):
        raise NotImplementedError

    def libraries_scan_authoritative(self, scan_result) -> bool:  # noqa: ARG002
        """Whether `scan_result` (this call's `libraries()` return value) can be
        trusted to reconcile libraries that are missing from it as removed.

        Default True: most backends are queried directly, so a result either
        reflects the server's real state or the request raised and never got
        here. Override this only if a backend's scan source can silently
        return a partial view of a healthy server without raising - see
        PlexClient, whose account-level global-id lookup does exactly that.
        """
        return True

    @abstractmethod
    def create_user(self, *args, **kwargs):
        raise NotImplementedError

    @abstractmethod
    def update_user(self, *args, **kwargs):
        raise NotImplementedError

    @abstractmethod
    def enable_user(self, user_id: str) -> bool:
        """Enable a user account on the media server.

        Args:
            user_id: The user's ID on the media server

        Returns:
            bool: True if the user was successfully enabled, False otherwise
        """
        raise NotImplementedError

    @abstractmethod
    def disable_user(self, user_id: str) -> bool:
        """Disable a user account on the media server.

        Args:
            user_id: The user's ID on the media serverFailed to disable

        Returns:
            bool: True if the user was successfully disabled, False otherwise
        """
        raise NotImplementedError

    @abstractmethod
    def delete_user(self, *args, **kwargs):
        """Delete the account, or raise when the server does not confirm it.

        The callers remove the Wizarr row when this returns, and also when
        it raises an error with a 404 response. So do not log an error and
        return, and do not raise a 404 for an account that can still be
        there. Never delete an administrator of the server.
        """
        raise NotImplementedError

    def reset_password(self, user_identifier: str, new_password: str) -> bool:  # noqa: ARG002
        """Reset a user's password on the media server.

        Default implementation does nothing and returns False. MediaClient
        subclasses that support password resets should override this method.

        Args:
            user_identifier: User ID, email, or token depending on server type
            new_password: The new password to set

        Returns:
            bool: True if successful, False otherwise
        """
        logging.warning(
            "%s does not implement password resets", self.__class__.__name__
        )
        return False

    def update_user_permissions(
        self, _user_identifier: str, _permissions: dict[str, bool]
    ) -> bool:
        """Update user permissions on the media server.

        Args:
            _user_identifier: User ID, email, or token depending on server type
            _permissions: Dict with keys: allow_downloads, allow_live_tv, allow_camera_upload

        Returns:
            bool: True if successful, False otherwise

        Note:
            Default implementation returns False. Media servers that support
            permission updates should override this method.
        """
        logging.warning(
            f"{self.__class__.__name__} does not support permission updates"
        )
        return False

    def update_user_libraries(
        self, _user_identifier: str, _library_names: list[str] | None
    ) -> bool:
        """Update user's library access on the media server.

        Args:
            _user_identifier: User ID, email, or token depending on server type
            _library_names: List of library names to grant access to, or None for all libraries

        Returns:
            bool: True if successful, False otherwise

        Note:
            Default implementation returns False. Media servers that support
            library access updates should override this method.
        """
        logging.warning(
            f"{self.__class__.__name__} does not support library access updates"
        )
        return False

    @abstractmethod
    def get_user(self, *args, **kwargs):
        raise NotImplementedError

    def get_user_details(self, user_identifier: str | int) -> MediaUserDetails:
        """Get detailed user information in standardized format.

        Args:
            user_identifier: User ID, email, or username depending on server type

        Returns:
            MediaUserDetails: Standardized user details with libraries and policies

        Note:
            Default implementation delegates to get_user() for backward compatibility.
            Media clients should override this method to return MediaUserDetails directly.
        """
        from app.services.media.user_details import MediaUserDetails

        # Fallback: use existing get_user and attempt basic conversion
        raw_details = self.get_user(user_identifier)

        return MediaUserDetails(
            user_id=str(user_identifier),
            username=raw_details.get("username", "Unknown"),
            email=raw_details.get("email"),
        )

    def _cache_user_metadata_batch(self, users: list[User]) -> None:
        """Cache metadata for a batch of users to improve performance.

        This method fetches detailed metadata for each user and caches it in the database
        to avoid repeated API calls when viewing user details.

        Args:
            users: List of User objects to cache metadata for
        """
        if not users:
            return

        cached_count = 0
        for user in users:
            try:
                # Determine the appropriate user identifier for this server type
                user_identifier = self._get_user_identifier_for_details(user)
                if not user_identifier:
                    continue

                # Get detailed metadata from the server
                details = self.get_user_details(user_identifier)

                # Update the standardized metadata columns in the User record
                user.update_standardized_metadata(details)
                cached_count += 1

            except Exception as e:
                import logging

                logging.warning(
                    "Failed to cache metadata for user %s: %s",
                    user.username,
                    e,
                )
                continue

        if cached_count > 0:
            try:
                db.session.commit()
                import logging

                logging.info("Cached metadata for %s users", cached_count)
            except Exception as e:
                import logging

                logging.error("Failed to commit metadata cache: %s", e)
                db.session.rollback()

    def _get_user_identifier_for_details(self, user: User) -> str | int | None:
        """Get the appropriate identifier to use for get_user_details() calls.

        Different server types use different identifiers (token, email, username).
        Subclasses should override this method to return the correct identifier.

        Args:
            user: User record

        Returns:
            Identifier to use for get_user_details(), or None if unavailable
        """
        # Default implementation uses token (works for most servers)
        return user.token if user.token else None

    @abstractmethod
    def now_playing(self):
        """Return a list of currently playing sessions for this media server.

        Returns:
            list: A list of session dictionaries with standardized keys including:
                - user_name: Name of the user currently playing
                - media_title: Title of the media being played
                - media_type: Type of media (movie, episode, track, etc.)
                - progress: Playback progress (0.0 to 1.0)
                - state: Playback state (playing, paused, buffering, stopped)
                - session_id: Unique identifier for the session
        """
        raise NotImplementedError

    def get_recent_items(
        self,
        library_id: str | None = None,  # noqa: ARG002
        limit: int = 10,  # noqa: ARG002
        library_names: Collection[str] | None = None,  # noqa: ARG002
    ) -> list[dict]:
        """Get recently added items from the media server.

        Args:
            library_id: Optional library ID to filter by
            limit: Maximum number of items to return
            library_names: Optional library names to filter by. Case does
                not matter. ``None`` uses all libraries.

        Returns:
            list: A list of recently added items with standardized keys:
                - title: Title of the media item
                - year: Release year (if available)
                - thumb: Thumbnail URL (if available)
                - type: Media type (movie, episode, track, etc.)
                - added_at: Unix timestamp when item was added
        """
        # Default implementation returns empty list
        # Subclasses should override this method
        return []

    @abstractmethod
    def statistics(self):
        """Return comprehensive server statistics including library counts, user activity, etc.

        Note: This method may trigger user synchronization and database writes.
        For health monitoring without database impact, use get_readonly_statistics() instead.

        Returns:
            dict: A dictionary containing:
                - library_stats: Library breakdown with counts per type
                - user_stats: User activity and count information
                - server_stats: Server health and performance metrics
                - content_stats: Content consumption and popular items
        """
        raise NotImplementedError

    def get_user_count(self) -> int:
        """Get lightweight user count without triggering full user sync.

        This method should provide a fast user count for health monitoring
        without the overhead of syncing user policies or metadata.

        Returns:
            int: Number of users on the server
        """
        # Default implementation uses existing statistics() but subclasses should override
        try:
            stats = self.statistics()
            return stats.get("user_stats", {}).get("total_users", 0)
        except Exception:
            return 0

    def get_server_info(self) -> dict:
        """Get lightweight server information without triggering user sync.

        This method should provide basic server health info for monitoring
        without the overhead of full user synchronization.

        Returns:
            dict: Basic server information (version, status, etc.)
        """
        # Default implementation uses existing statistics() but subclasses should override
        try:
            stats = self.statistics()
            return {
                "version": stats.get("server_stats", {}).get("version", "Unknown"),
                "transcoding_sessions": stats.get("server_stats", {}).get(
                    "transcoding_sessions", 0
                ),
                "active_sessions": stats.get("user_stats", {}).get(
                    "active_sessions", 0
                ),
            }
        except Exception:
            return {
                "version": "Unknown",
                "transcoding_sessions": 0,
                "active_sessions": 0,
            }

    def get_readonly_statistics(self) -> dict:
        """Get lightweight statistics for health monitoring without database writes.

        This method provides essential server statistics for health cards
        without triggering heavy user synchronization that can cause database locks.
        Subclasses should override this to provide efficient readonly access.

        Returns:
            dict: Lightweight statistics with user count and server info
        """
        return {
            "user_stats": {
                "total_users": self.get_user_count(),
                "active_sessions": 0,  # Will be populated by subclass overrides
            },
            "server_stats": self.get_server_info(),
            "library_stats": {},  # Minimal for health cards
            "content_stats": {},  # Minimal for health cards
        }

    def join(
        self,
        username: str,
        password: str,
        confirm: str,
        email: str,
        code: str,
    ):
        """Process user invitation for this media server.

        This is a template method that handles notifications after successful user creation.
        Subclasses should implement _do_join() instead of overriding this method.

        Args:
            username: Username for the new account
            password: Password for the new account
            confirm: Password confirmation
            email: Email address for the new account
            code: Invitation code being used

        Returns:
            tuple: (success: bool, message: str)
        """
        # Call the concrete implementation
        success, message = self._do_join(username, password, confirm, email, code)

        # Send notification on successful join
        if success:
            try:
                notify(
                    "New User",
                    f"User {username} has joined your server! 🎉",
                    tags="tada",
                    event_type="user_joined",
                )
            except Exception as exc:
                logging.warning("Failed to send join notification: %s", exc)

            try:
                user = (
                    User.query.filter_by(
                        code=code, server_id=getattr(self, "server_id", None)
                    )
                    .order_by(User.id.desc())
                    .first()
                )
                if user:
                    send_user_lifecycle_email(
                        user,
                        event_type="activated",
                        server_name=user.server.name if user.server else None,
                        expires_at=user.expires,
                    )
            except Exception as exc:
                logging.warning("Failed to send activation email: %s", exc)

        return success, message

    def use_ldap_login(self, user_id: str, username: str, password: str) -> bool:  # noqa: ARG002
        """Let the media server sign in this user with LDAP, if it can.

        Called after a join that also made a directory user. Return True when
        the server uses LDAP for the user from now on.
        """
        return False

    @abstractmethod
    def _do_join(
        self,
        username: str,
        password: str,
        confirm: str,
        email: str,
        code: str,
    ):
        """Process user invitation for this media server (implementation method).

        This method should be implemented by subclasses to handle the actual user creation logic.
        Notifications are handled automatically by the public join() method.

        Args:
            username: Username for the new account
            password: Password for the new account
            confirm: Password confirmation
            email: Email address for the new account
            code: Invitation code being used

        Returns:
            tuple: (success: bool, message: str)
        """
        raise NotImplementedError

    @abstractmethod
    def scan_libraries(self, url: str | None = None, token: str | None = None):
        """Scan available libraries on this media server.

        Args:
            url: Optional server URL override
            token: Optional API token override

        Returns:
            dict: Library name -> library ID mapping
        """
        raise NotImplementedError

    def invite_home(
        self, email: str, sections: list[str], allow_sync: bool, allow_channels: bool
    ):
        """Invite a user to the home server (if supported).

        Args:
            email: Email address of the user to invite
            sections: List of library sections to grant access to
            allow_sync: Whether to allow syncing
            allow_channels: Whether to allow channel access
        """
        raise NotImplementedError("invite_home not implemented for this server type")

    def invite_friend(
        self, email: str, sections: list[str], allow_sync: bool, allow_channels: bool
    ):
        """Invite a user as a friend (if supported).

        Args:
            email: Email address of the user to invite
            sections: List of library sections to grant access to
            allow_sync: Whether to allow syncing
            allow_channels: Whether to allow channel access
        """
        raise NotImplementedError("invite_friend not implemented for this server type")


# ---------------------------------------------------------------------------
# Shared helpers for simple REST JSON backends
# ---------------------------------------------------------------------------


class RestApiMixin(MediaClient):
    """Mixin that adds minimal HTTP helpers for JSON-based REST APIs.

    Subclasses only need to implement ``_headers`` if they require
    authentication headers beyond the defaults.  The mixin centralises
    logging, error handling and URL joining so individual back-ends can keep
    their method bodies small and readable.
    """

    # ------------------------------------------------------------------
    # Customisation hooks
    # ------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        """Return default headers for every request (override as needed)."""
        return {
            "Accept": "application/json",
        }

    # ------------------------------------------------------------------
    # Thin wrappers around ``requests`` so subclasses never import it
    # ------------------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        expected_error: Callable[[Any], bool] | None = None,
        **kwargs,
    ):
        """Make HTTP request with consistent error handling and logging.

        The call uses the shared pooled session, so it reuses TCP/TLS
        connections. A ``timeout`` keyword overrides ``self.timeout`` for this
        call only. ``expected_error`` gets the response of a failed request.
        When it returns True, the error is raised without the ERROR line,
        because the caller handles it.
        """
        if self.url is None:
            raise ValueError("Media server URL is not configured")

        url = f"{self.url.rstrip('/')}{path}"
        timeout = kwargs.pop("timeout", None) or self.timeout

        logging.info("%s %s", method.upper(), outbound.redact_urls(url))
        try:
            # Some clients get an auth token in _headers(). Count a failure
            # there as a remote error too.
            headers = {**self._headers(), **kwargs.pop("headers", {})}
            response = get_http_session().request(
                method, url, headers=headers, timeout=timeout, **kwargs
            )
            logging.info("→ %s", response.status_code)
            response.raise_for_status()
            # requests follows a 302 or a 303 with a GET. The answer can be
            # 200 then (a sign-in page), but nothing was deleted.
            if (
                method.upper() == "DELETE"
                and getattr(response, "history", None)
                and response.request.method != "DELETE"
            ):
                raise NotConfirmedError("The server redirected the delete request")
            return response
        except Exception as e:
            self.remote_errors += 1
            self._redact_error(e)
            if not (expected_error and expected_error(getattr(e, "response", None))):
                logging.error("Request failed: %s", e)
            raise

    def _redact_error(self, exc: Exception) -> None:
        """Remove secrets from the text of *exc* before the log line and the raise.

        This removes the user info, query and fragment of each URL. A
        backend that sends a secret in another place can remove it here too.
        """
        outbound.redact_exception(exc)

    def _confirms_state(
        self, answer: Any, user_id: str, field: str, enabled: bool
    ) -> bool:
        """True when *answer* is the account *user_id* in the state asked for.

        For ``enable_user`` and ``disable_user``. A status of 200 is not
        sufficient: the sign-in page of a proxy before the server has it too,
        and a server can answer 200 and change nothing.
        """
        confirmed = (
            isinstance(answer, dict)
            and str(answer.get("id")) == str(user_id)
            and answer.get(field) is enabled
        )
        if not confirmed:
            logging.warning(
                "%s: the server did not confirm %s=%s for the account %s",
                type(self).__name__,
                field,
                enabled,
                user_id,
            )
        return confirmed

    # Confirmed deletes ---------------------------------------------------

    def _fetch_all_accounts(self) -> dict[str, Any]:
        """Return each account of the server by id.

        Optional. For a server whose ``_fetch_remote_users`` leaves accounts
        out.
        """
        return self._fetch_remote_users()

    def _complete_user_list(self) -> dict[str, Any]:
        """Return all accounts of the server by id, or raise.

        The error has no 404 response: a 404 for the list does not say that
        one account is gone. An empty list is an error too, because the
        account that Wizarr uses is always on it.
        """
        try:
            accounts = self._fetch_all_accounts()
        except requests.HTTPError as exc:
            raise NotConfirmedError(f"Could not read the user list: {exc}") from exc
        if not accounts:
            raise NotConfirmedError("The server returned an empty user list")
        return accounts

    def _is_administrator(self, account: dict[str, Any]) -> bool:
        """True when *account* of the user list is an administrator."""
        raise NotImplementedError

    def _refuse_administrator(self, account: dict[str, Any], user_id: str) -> None:
        if self._is_administrator(account):
            raise ProtectedAccountError(
                f"Wizarr does not delete the account '{user_id}': "
                "it is an administrator of the server"
            )

    def _delete_account(self, path: str, user_id: str) -> None:
        """Delete the account *user_id* at *path*, for ``delete_user``.

        A 404 means "the account is gone" only when the user list does not
        have the account. A reverse proxy also answers 404 when the server
        behind it is down.
        """
        account = self._complete_user_list().get(user_id)
        if account is not None:
            self._refuse_administrator(account, user_id)
        try:
            self.delete(path)
        except requests.HTTPError as exc:
            if getattr(exc.response, "status_code", None) != 404:
                raise
            if account is not None:
                raise NotConfirmedError(
                    f"404 for the account '{user_id}', but it is on the user list"
                ) from exc
            logging.info("The account %s is already gone on the server", user_id)

    # Convenience helpers ------------------------------------------------

    def get(self, path: str, **kwargs):
        """Make GET request to API endpoint."""
        return self._request("GET", path, **kwargs)

    def post(self, path: str, **kwargs):
        """Make POST request to API endpoint."""
        return self._request("POST", path, **kwargs)

    def patch(self, path: str, **kwargs):
        """Make PATCH request to API endpoint."""
        return self._request("PATCH", path, **kwargs)

    def delete(self, path: str, **kwargs):
        """Make DELETE request to API endpoint."""
        return self._request("DELETE", path, **kwargs)

    def put(self, path: str, **kwargs):
        """Make PUT request to API endpoint."""
        return self._request("PUT", path, **kwargs)

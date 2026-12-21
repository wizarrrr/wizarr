"""A session that a logout or a new session id ended stays ended.

The admin pages send htmx requests by themselves (the Home cards, the
polling). Flask-Session stores the session again at the end of each request
(SESSION_REFRESH_EACH_REQUEST), with the data that the request loaded. Other
requests of the same browser brought back a session that a logout ended:

- A request that loaded the session before the logout and ended after it
  stored the signed-in session again and gave the browser its cookie back.
  A change to the session (a CSRF token, a flash message, a Flask-Login key,
  a passkey step) did not stop it.
- A request that the browser sent before it got the logout response came
  with the old session cookie and the "remember me" cookie. Flask-Login
  signed it in again with the remember cookie.

A new session id (regenerate: each sign-in, a password change) had the same
problem: such a request gave the browser a cookie that replaced the new one,
and the browser was signed out.

The end of a session writes a marker for its id in a store of its own (the
"ended" folder in the session folder): a logout (the request clears the
session that it loaded) and a new id (regenerate). The marker goes in before
Flask-Session removes the session. Then:

- A request that loaded the session reads the marker after it stored the
  session. With a marker, it removes the session again and sends no session
  cookie. A request that ends at the same moment as the logout finds the
  marker, or it stored the session before the logout removed it.
- A request with the cookie of a logged-out session does not sign in with the
  remember cookie.
- A background request (htmx, fetch) with the cookie of an ended session, up
  to STALE_SECONDS after the end, sends no session cookie and no remember
  cookie: the browser can have newer ones. A page load or a form gets a new
  session as usual, so a browser that kept an old cookie can always sign in.

Cost: one read in the marker store, only for a request that stored the
session that it loaded, or for a request with a session cookie that the
session store does not have. The wrapper uses only the public API of
Flask-Session: the session id, session_class, regenerate,
should_set_storage and save_session.
"""

import logging
import time
from pathlib import Path

from app.utils.session_cache import RobustFileSystemCache

logger = logging.getLogger(__name__)

# A request that loaded a session before its end can run until the worker
# timeout (GUNICORN_TIMEOUT, 120 seconds by default). The marker stays longer.
MARKER_SECONDS = 3600
# Over this number of files, the marker store removes the expired markers,
# then the oldest. The markers do not count against SESSION_FILE_THRESHOLD.
MARKER_FILES = 10000
# A background request that the browser sent before it got the response that
# ended its session comes in a few seconds.
STALE_SECONDS = 60
CLEARED = "cleared"  # a logout
NEW_ID = "new_id"
EXTENSION = "ended_sessions"


class EndedSessionInterface:
    """Wrap the Flask-Session interface. Do not bring back an ended session."""

    def __init__(self, inner, markers):
        self._inner = inner
        self._markers = markers

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def open_session(self, app, req):
        session = self._inner.open_session(app, req)
        cookie_sid = req.cookies.get(app.config["SESSION_COOKIE_NAME"])
        if not cookie_sid:
            return session
        if session.sid == cookie_sid:
            # The store had the session of the cookie.
            session.loaded_sid = cookie_sid
            return session
        ended = self._ended(cookie_sid)
        if ended is None:
            return session
        how, at = ended
        if how == CLEARED:
            # As after logout_user(): Flask-Login does not sign in with the
            # remember cookie, and the response deletes it.
            session["_remember"] = "clear"
        # A server clock that goes back gives a negative age: no stale rule.
        if _background(req) and 0 <= time.time() - at < STALE_SECONDS:
            session.stale = True
        return session

    def regenerate(self, session) -> None:
        if session and _loaded(session):
            self._end(session.sid, NEW_ID)
        self._inner.regenerate(session)

    def save_session(self, app, session, response):
        if getattr(session, "stale", False):
            _drop_cookies(response, {_session_cookie(app), _remember_cookie(app)})
            return None
        loaded = _loaded(session)
        if loaded and not session and session.modified:
            # The marker goes in before Flask-Session removes the session.
            self._end(session.sid, CLEARED)
        result = self._inner.save_session(app, session, response)
        # The check comes after the save: a request that stored the session
        # before the marker went in also stored it before the logout (or the
        # new id) removed it.
        if (
            loaded
            and session
            and self._inner.should_set_storage(app, session)
            and self._ended(session.sid)
        ):
            # Another request ended the session while this one ran.
            self._remove(app, session.sid)
            _drop_cookies(response, {_session_cookie(app)})
        return result

    def _end(self, sid: str, how: str) -> None:
        if not self._markers.set(sid, (how, time.time()), timeout=MARKER_SECONDS):
            logger.warning(
                "Could not store the end of a session. A request that runs at "
                "the same time can bring the session back."
            )

    def _ended(self, sid: str):
        """(how, time) of the end of the session *sid*, or None."""
        return self._markers.get(sid)

    def _remove(self, app, sid: str) -> None:
        """Remove the stored session *sid*, as Flask-Session does for an empty one."""
        ended = self._inner.session_class(sid=sid)
        ended.modified = True
        self._inner.save_session(app, ended, app.response_class())


def _loaded(session) -> bool:
    """True when the session still has the id that the store had for it."""
    return session.sid == getattr(session, "loaded_sid", None)


def _background(req) -> bool:
    """True for an htmx or fetch request. False for a page load or a form."""
    if req.headers.get("HX-Request"):
        return True
    mode = req.headers.get("Sec-Fetch-Mode")
    return mode is not None and mode != "navigate"


def _session_cookie(app) -> str:
    return app.config["SESSION_COOKIE_NAME"]


def _remember_cookie(app) -> str:
    return app.config.get("REMEMBER_COOKIE_NAME", "remember_token")


def _drop_cookies(response, names: set[str]) -> None:
    """Remove the Set-Cookie headers of the cookies *names* from *response*."""
    cookies = response.headers.getlist("Set-Cookie")
    kept = [
        cookie for cookie in cookies if cookie.split("=", 1)[0].strip() not in names
    ]
    if len(kept) != len(cookies):
        response.headers.setlist("Set-Cookie", kept)


def marker_store(sessions) -> RobustFileSystemCache:
    """The marker store: the "ended" folder in the folder of *sessions*."""
    return RobustFileSystemCache(
        str(Path(sessions.cache_dir) / "ended"),
        threshold=MARKER_FILES,
        default_timeout=MARKER_SECONDS,
        mode=0o600,
    )


def init_session_end(app) -> None:
    markers = marker_store(app.config["SESSION_CACHELIB"])
    app.extensions[EXTENSION] = markers
    app.session_interface = EndedSessionInterface(  # type: ignore[assignment]
        app.session_interface, markers
    )

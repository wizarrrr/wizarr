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

The end of a session writes a marker for its id in the session store: a
logout (the request clears the session that it loaded) or a new id
(regenerate). When the session id of a request has a marker:

- A request that loaded the session does not store it and does not set a
  session cookie.
- A request sent before a logout does not sign in with the remember cookie.
- A request sent before a new id (up to STALE_SECONDS) does not set a
  session cookie. The browser keeps its new cookie.

The check reads the store once: for a request that stores the session that
it loaded, or for a request with a session cookie that the store does not
have. The wrapper uses only the public API of Flask-Session (the session id,
regenerate, should_set_storage) and our session store (SESSION_CACHELIB).
"""

import time

# A request that loaded a session before its end can run until the worker
# timeout (GUNICORN_TIMEOUT, 120 seconds by default).
MARKER_SECONDS = 3600
# A request that the browser sent before it got its new session id comes in
# a few seconds. After this time, a browser that kept the old cookie (for
# example, it did not get the response) can start a new session.
STALE_SECONDS = 60
MARKER_PREFIX = "ended_session:"
CLEARED = "cleared"  # a logout
NEW_ID = "new_id"


class EndedSessionInterface:
    """Wrap the Flask-Session interface. Do not bring back an ended session."""

    def __init__(self, inner, store):
        self._inner = inner
        self._store = store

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
        elif time.time() - at < STALE_SECONDS:
            session.stale = True
        return session

    def regenerate(self, session) -> None:
        if session and _loaded(session):
            self._end(session.sid, NEW_ID)
        self._inner.regenerate(session)

    def save_session(self, app, session, response):
        if getattr(session, "stale", False):
            return None
        if _loaded(session):
            if not session:
                if session.modified:
                    self._end(session.sid, CLEARED)
            elif self._inner.should_set_storage(app, session) and self._ended(
                session.sid
            ):
                return None
        return self._inner.save_session(app, session, response)

    def _end(self, sid: str, how: str) -> None:
        # Before Flask-Session removes the session: a request that finds the
        # session gone also finds the marker.
        self._store.set(MARKER_PREFIX + sid, (how, time.time()), timeout=MARKER_SECONDS)

    def _ended(self, sid: str):
        """(how, time) of the end of the session *sid*, or None."""
        return self._store.get(MARKER_PREFIX + sid)


def _loaded(session) -> bool:
    """True when the session still has the id that the store had for it."""
    return session.sid == getattr(session, "loaded_sid", None)


def init_session_end(app) -> None:
    app.session_interface = EndedSessionInterface(  # type: ignore[assignment]
        app.session_interface, app.config["SESSION_CACHELIB"]
    )

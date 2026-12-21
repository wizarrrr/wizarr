"""A session that a logout ended stays ended.

The admin pages send htmx requests by themselves (the Home cards, the
polling). Flask-Session stores the session again at the end of each request
(SESSION_REFRESH_EACH_REQUEST), also when the request did not change it. A
request that loaded the session before a logout and ended after it stored
the signed-in session again, and its response gave the browser the session
cookie back: the admin stayed signed in.

The wrapper below does not store a session that the request did not change
when the stored copy is gone. A logout, or a new session id at a sign-in,
removed it during the request.
"""


class EndedSessionInterface:
    """Wrap the Flask-Session interface. Do not bring back an ended session."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def open_session(self, app, req):
        return self._inner.open_session(app, req)

    def save_session(self, app, session, response):
        if session and not session.modified and self._ended(session):
            return None
        return self._inner.save_session(app, session, response)

    def _ended(self, session) -> bool:
        store_id = self._inner._get_store_id(session.sid)
        return self._inner._retrieve_session_data(store_id) is None


def init_session_end(app) -> None:
    app.session_interface = EndedSessionInterface(app.session_interface)  # type: ignore[assignment]

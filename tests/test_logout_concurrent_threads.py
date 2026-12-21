"""A logout stays in effect when other requests of the browser run at the
same time: real HTTP requests to a threaded server, one thread each.

The admin pages send htmx requests by themselves. A browser keeps the cookies
of the response that comes last. See app/security/session_end.py.
"""

import http.client
import random
import threading
import time

import pytest
from werkzeug.serving import make_server

SIGN_IN = "username=testadmin&password=TestPass123"
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
HTMX = {"HX-Request": "true"}
WAIT = 10  # seconds; a test fails instead of a hang


@pytest.fixture
def server(app, admin_user):
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv.server_port
    srv.shutdown()
    thread.join(WAIT)


def call(port, method, path, cookies, body=None, headers=None):
    """Send a request. Returns (status, {cookie: value, "" for a deletion}, end)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=WAIT)
    sent = {**(headers or {}), **(FORM if body is not None else {})}
    if cookies:
        sent["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    conn.request(method, path, body=body, headers=sent)
    response = conn.getresponse()
    response.read()
    set_cookies = {}
    for name, value in response.getheaders():
        if name.lower() == "set-cookie":
            key, _, rest = value.partition("=")
            set_cookies[key.strip()] = rest.split(";", 1)[0]
    conn.close()
    return response.status, set_cookies, time.monotonic()


def apply(jar, set_cookies):
    for key, value in set_cookies.items():
        if value:
            jar[key] = value
        else:
            jar.pop(key, None)


def sign_in(port, remember=False):
    jar = {}
    apply(jar, call(port, "GET", "/login", jar)[1])
    body = SIGN_IN + ("&remember=on" if remember else "")
    status, set_cookies, _end = call(port, "POST", "/login", jar, body)
    assert status == 302
    apply(jar, set_cookies)
    assert signed_in(port, jar)
    return jar


def signed_in(port, jar):
    return call(port, "GET", "/admin", jar)[0] == 200


def stored(app, sid):
    interface = app.session_interface
    return interface.cache.get(interface._get_store_id(sid)) is not None


def apply_in_order(jar, results):
    """Apply the responses in the order in which they ended."""
    for _end, set_cookies in sorted(results, key=lambda result: result[0]):
        apply(jar, set_cookies)


def test_card_that_stores_the_session_after_the_logout(app, server, monkeypatch):
    """The card stores the session after the logout removed it (fixed order)."""
    jar = sign_in(server)
    old = dict(jar)
    sid = old["session"]
    sessions = app.config["SESSION_CACHELIB"]
    real_set = sessions.set
    card_saves, logout_done = threading.Event(), threading.Event()

    def set_after_the_logout(key, value, *args, **kwargs):
        if key.endswith(sid) and not logout_done.is_set():
            card_saves.set()
            assert logout_done.wait(WAIT)
        return real_set(key, value, *args, **kwargs)

    monkeypatch.setattr(sessions, "set", set_after_the_logout)
    card = {}
    thread = threading.Thread(
        target=lambda: card.update(
            result=call(server, "GET", "/needs-you-card", old, headers=HTMX)
        )
    )
    thread.start()
    assert card_saves.wait(WAIT)
    status, set_cookies, _end = call(server, "POST", "/logout", old, "")
    assert status == 302
    logout_done.set()
    thread.join(WAIT)

    apply(jar, set_cookies)
    apply(jar, card["result"][1])
    assert "session" not in card["result"][1]
    assert not stored(app, sid)
    assert not signed_in(server, jar)


def test_slow_card_that_ends_after_the_logout(app, server, monkeypatch):
    """P1: the card loads the session, the logout runs, the card ends last."""
    real = app.view_functions["admin.needs_you_card"]

    def slow(*args, **kwargs):
        time.sleep(0.2)
        return real(*args, **kwargs)

    monkeypatch.setitem(app.view_functions, "admin.needs_you_card", slow)
    for _ in range(3):
        jar = sign_in(server)
        old = dict(jar)
        card = {}
        thread = threading.Thread(
            target=lambda old=old, card=card: card.update(
                result=call(server, "GET", "/needs-you-card", old, headers=HTMX)
            )
        )
        thread.start()
        time.sleep(0.05)
        status, set_cookies, _end = call(server, "POST", "/logout", old, "")
        assert status == 302
        apply(jar, set_cookies)
        thread.join(WAIT)
        apply(jar, card["result"][1])

        assert not stored(app, old["session"])
        assert not signed_in(server, jar)


@pytest.mark.parametrize("headers", [HTMX, {}], ids=["htmx", "page load"])
def test_request_sent_before_the_logout_response(app, server, headers):
    """P2: the request comes after the logout, with the old cookies."""
    for _ in range(3):
        jar = sign_in(server, remember=True)
        old = dict(jar)
        assert "remember_token" in old
        apply(jar, call(server, "POST", "/logout", old, "")[1])
        apply(jar, call(server, "GET", "/needs-you-card", old, headers=headers)[1])

        assert not signed_in(server, jar)


def test_cards_that_poll_during_the_logout(app, server):
    """P3: 8 threads poll with the session cookie while the logout runs."""
    for _ in range(5):
        jar = sign_in(server)
        old = dict(jar)
        results = []
        stop = threading.Event()

        def poll(old=old, results=results, stop=stop):
            while not stop.is_set():
                status, set_cookies, end = call(
                    server, "GET", "/needs-you-card", old, headers=HTMX
                )
                results.append((end, set_cookies))

        threads = [threading.Thread(target=poll) for _ in range(8)]
        for thread in threads:
            thread.start()
        time.sleep(random.uniform(0.02, 0.08))
        _status, set_cookies, end = call(server, "POST", "/logout", old, "")
        results.append((end, set_cookies))
        stop.set()
        for thread in threads:
            thread.join(WAIT)
        apply_in_order(jar, results)

        assert not stored(app, old["session"])
        assert not signed_in(server, jar)


def test_home_cards_and_the_logout_start_together(app, server):
    """P6: 4 card requests and the logout start at the same moment."""
    for _ in range(10):
        jar = sign_in(server)
        old = dict(jar)
        results = []
        start = threading.Barrier(5, timeout=WAIT)

        def send(
            method, path, body=None, headers=None, old=old, results=results, start=start
        ):
            start.wait()
            _status, set_cookies, end = call(
                server, method, path, old, body, headers=headers
            )
            results.append((end, set_cookies))

        threads = [
            threading.Thread(target=send, args=("GET", "/needs-you-card", None, HTMX))
            for _ in range(4)
        ]
        threads.append(threading.Thread(target=send, args=("POST", "/logout", "")))
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(WAIT)
        apply_in_order(jar, results)

        assert not stored(app, old["session"])
        assert not signed_in(server, jar)

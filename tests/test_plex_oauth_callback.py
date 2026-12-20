"""Plex OAuth returns the user to Wizarr instead of stranding them on plex.tv.

Sign-in happens on app.plex.tv in a second window. Without a ``forwardUrl`` the
browser has nowhere to go once Plex is done, so the user is left sitting on
Plex's own screen while the invite page waits behind it - on mobile, where the
second window is a whole tab, there is no way back at all.
"""

from pathlib import Path

STATIC_JS = Path(__file__).resolve().parents[1] / "app/static/js"
PLEX_OAUTH_JS = STATIC_JS / "plex-oauth.js"
PLEX_JOIN_JS = STATIC_JS / "pages/plex-join.js"
PLEX_CALLBACK_JS = STATIC_JS / "pages/plex-callback.js"


def test_callback_page(client):
    # Plex forwards the browser here with no session of its own to present.
    resp = client.get("/plex/callback")
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)

    # The callback carries the form it needs when the opener is gone.
    assert 'action="/join"' in page
    assert 'name="code"' in page
    assert 'name="token"' in page

    # The sign-in code is in the page module that the page loads.
    assert "js/pages/plex-callback.js" in page
    html = PLEX_CALLBACK_JS.read_text()

    # Whether to step aside is decided by whether the window that opened us is
    # still on screen, read from the opener's own visibilityState - not from
    # the device, the window size, or the pointer type, all of which misjudge
    # cases like a touchscreen laptop.
    assert 'visibilityState === "visible"' in html
    assert "openerIsVisible()" in html
    assert "window.opener" in html

    # Closing a tab lets the browser surface whatever it likes, which is the
    # mobile failure this page exists to prevent. It only ever navigates; the
    # opener is what closes the desktop popup.
    assert "window.close()" not in html
    assert "window.close()" not in page

    # If the opener redeems the invite first, the session is shared, so the
    # visible window follows it to the wizard rather than stranding the user.
    assert "goToWizard" in html
    assert 'data-wizard-url="/wizard/"' in page

    # The template must not reference a script that is not shipped.
    assert "js/plex-oauth.js" in page
    assert PLEX_OAUTH_JS.exists()


def test_shared_helpers_expose_the_coordination_api():
    """The invite page and the callback page share this state via localStorage."""
    source = PLEX_OAUTH_JS.read_text()

    for helper in (
        "function plexOAuthRead",
        "function plexOAuthWrite",
        "function plexOAuthClear",
        "function plexOAuthClaim",
        "async function plexOAuthPollToken",
    ):
        assert helper in source


def test_invite_page(client):
    # No code renders the invite page with an error, which is enough to get the
    # Plex sign-in markup without standing up an invitation.
    page = client.post("/join", data={}).get_data(as_text=True)
    assert "js/pages/plex-join.js" in page
    assert "js/plex-oauth.js" in page
    assert 'data-callback-url="/plex/callback"' in page
    # The sign-in code is in the page module that the page loads.
    html = PLEX_JOIN_JS.read_text()

    # The regression itself: without forwardUrl the user never comes back.
    assert "forwardUrl" in html
    assert "form.dataset.callbackUrl" in html

    # The callback can only finish the sign-in if the pin id was left behind
    # before the browser went to Plex.
    assert "plexOAuthWrite" in html
    assert "pinId" in html

    # Both pages can end up holding the token, and an invite must not be
    # redeemed twice.
    assert 'plexOAuthClaim("opener")' in html
    assert 'claimedBy === "callback"' in html

    # On mobile the invite page is a background tab the browser may still run.
    # If it finished from there it would close the callback tab the user is
    # looking at, and the browser then surfaces some unrelated tab - observed
    # on Safari. A hidden invite page must stand down and let the callback
    # finish.
    assert 'document.visibilityState !== "visible"' in html

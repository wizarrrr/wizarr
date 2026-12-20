/**
 * Page module of /plex/callback (plex-oauth-callback.html). Plex sends the
 * sign-in window here. When the invite page that opened it is gone or
 * hidden (the normal case on a phone), this page finishes the sign-in with
 * the state that js/plex-oauth.js keeps in localStorage. Texts and URLs
 * come from the data-* attributes of #plex-callback.
 */
(function () {
    const page = document.getElementById("plex-callback");
    const spinner = document.getElementById("plex-callback-spinner");
    const heading = document.getElementById("plex-callback-heading");
    const message = document.getElementById("plex-callback-message");
    const retry = document.getElementById("plex-callback-retry");

    const state = plexOAuthRead();
    const inviteBase = page.dataset.inviteUrl;

    function stop(title, text, showRetry) {
        spinner.hidden = true;
        heading.textContent = title;
        message.textContent = text;
        if (showRetry && state && state.code) {
            retry.addEventListener("click", function () {
                window.location.href = inviteBase + encodeURIComponent(state.code);
            });
            retry.hidden = false;
        }
    }

    function nothingToFinish() {
        // A bookmarked or directly opened callback URL, or storage we
        // could not write to when the sign-in started.
        stop(page.dataset.msgNothingTitle, page.dataset.msgNothingText, false);
    }

    function goToWizard() {
        window.location.href = page.dataset.wizardUrl;
    }

    // Is the window that opened us still on screen for the user?
    //
    // This is the whole question, and it is not "what kind of device is
    // this". On a desktop the invite page is a separate window sitting
    // behind this popup: still visible. On a phone the invite page is a
    // background tab: hidden. The Page Visibility API reports exactly that,
    // and the opener is same-origin (our own invite page) so we can read
    // it directly. Touch screens, window size and zoom do not come into
    // it - a visible window is a visible window.
    //
    // When the opener is visible it is already polling and will submit the
    // sign-in in its own window and close this popup, so we do nothing and
    // let it. When the opener is hidden or gone, this page is the only
    // thing the user can see, so we finish here.
    function openerIsVisible() {
        try {
            const o = window.opener;
            return (
                !!o && !o.closed && o.document.visibilityState === "visible"
            );
        } catch (e) {
            // Opener navigated away or is otherwise unreadable. Treat it as
            // gone and finish here, which is the safe default: better to
            // finish in a window we did not need to than to wait on a window
            // that is never coming back.
            return false;
        }
    }

    async function finish() {
        if (!(await plexOAuthClaim("callback"))) {
            // The opener redeemed the invite first. It shares our session,
            // so the wizard is reachable from here too - go there rather
            // than tell the user to find another window. The short wait lets
            // the opener's POST establish the session before we navigate.
            stop(page.dataset.msgDoneTitle, page.dataset.msgDoneText, false);
            setTimeout(goToWizard, 2000);
            return;
        }

        const deadline = Date.now() + 120000;
        while (Date.now() < deadline) {
            let token;
            try {
                token = await plexOAuthPollToken(state);
            } catch (e) {
                stop(page.dataset.msgFailedTitle, e.message, true);
                return;
            }
            if (token) {
                document.getElementById("plex-callback-code").value = state.code;
                document.getElementById("plex-callback-token").value = token;
                // Clear only when leaving this page actually commits. If
                // the submit fails to navigate, the stored state is the
                // only thing that lets the sign-in be retried.
                window.addEventListener("pagehide", plexOAuthClear);
                // Submitting navigates THIS window to the wizard, so the
                // user lands there in the window they are looking at. This
                // page never closes itself: closing a tab lets the browser
                // surface whatever it likes, which is the mobile failure the
                // page exists to prevent. On desktop the opener closes the
                // popup instead.
                document.getElementById("plex-callback-form").submit();
                return;
            }
            await new Promise((r) => setTimeout(r, 1000));
        }
        stop(page.dataset.msgTimeoutTitle, page.dataset.msgTimeoutText, true);
    }

    if (openerIsVisible()) {
        // The invite page is on screen and finishing the job; it will close
        // this popup. Sit tight. If it somehow never does - it died, or Plex
        // returned here but the opener stopped polling - take over rather
        // than leave the user on a spinner forever.
        setTimeout(function () {
            if (state) {
                finish();
            } else {
                nothingToFinish();
            }
        }, 60000);
        return;
    }

    if (!state) {
        nothingToFinish();
        return;
    }

    finish();
})();

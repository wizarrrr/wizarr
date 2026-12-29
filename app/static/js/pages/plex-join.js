/**
 * Page module of the invite page with the Plex sign-in (invite.html,
 * join_method "plex"). "Join Server" opens the Plex sign-in in a pop-up and
 * sends the Plex token with the invite code to POST /join.
 *
 * Needs js/vendor/bowser.min.js (browser name for the Plex headers) and
 * js/plex-oauth.js (the state shared with the /plex/callback page).
 * Texts and URLs come from the data-* attributes of #plex-join-form.
 */
const form = document.getElementById('plex-join-form');

function showPlexError(message) {
    const box = document.querySelector("#plex-oauth-error");
    if (!box) return;
    box.textContent = message;
    box.hidden = false;
}

// adapted from overseerr
async function oauth() {
    const errorBox = document.querySelector("#plex-oauth-error");
    if (errorBox) errorBox.hidden = true;

    const popup = window.open("", "Plex", 'width=600, height=700, toolbar=no, menubar=no');
    if (!popup) {
        // Popup blocker. Without this the next line throws and the user
        // is left staring at a button that appears to do nothing.
        showPlexError(form.dataset.msgBlocked);
        return;
    }

    const plexHeaders = plexOAuthHeaders();
    // Ask Plex to send the browser back to us when it is done. On a phone
    // the sign-in window is a whole tab, so without somewhere to return to
    // the user is simply left on Plex's page. Path from Flask so a prefixed
    // mount resolves, origin from the browser so it is the one the user
    // actually arrived on.
    const forwardUrl = window.location.origin + form.dataset.callbackUrl;

    let pin;
    try {
        pin = await plexOAuthPin(plexHeaders, form.dataset.plexProduct);
    } catch (err) {
        if (!popup.closed) popup.close();
        window.focus();
        showPlexError(form.dataset.msgFailed);
        return;
    }

    // Everything the callback needs to finish the sign-in without us. The
    // tab that opened it may be frozen or discarded by the time Plex comes
    // back, which is normal on mobile.
    plexOAuthWrite({
        pinId: pin.id,
        clientId: plexHeaders['X-Plex-Client-Identifier'],
        code: document.querySelector("#code")?.value || "",
    });

    popup.location.href = plexOAuthUrl(pin, plexHeaders, forwardUrl);

    // The token still arrives by polling the PIN: forwardUrl returns the
    // browser to us but carries nothing. Once we have it we are
    // responsible for closing the popup - otherwise it sits in front of
    // the wizard and the user never sees the next step.
    const PIN_TIMEOUT_MS = 5 * 60 * 1000;

    let authToken;
    try {
        authToken = await new Promise((resolve, reject) => {
            const deadline = Date.now() + PIN_TIMEOUT_MS;
            const interval = setInterval(async () => {
                try {
                    const resp = await fetch(`https://plex.tv/api/v2/pins/${pin.id}`, {
                        headers: plexHeaders
                    }).then(r => r.json())

                    if (resp?.errors?.length) {
                        clearInterval(interval);
                        return reject(new Error(resp.errors[0]?.message || "Plex returned an error"));
                    }
                    if (resp?.authToken) {
                        clearInterval(interval);
                        return resolve(resp.authToken);
                    }
                    // The callback page took over because this window
                    // looked gone. Stand down rather than race it.
                    if (plexOAuthRead()?.claimedBy === "callback") {
                        clearInterval(interval);
                        return;
                    }
                    // Checked *after* the poll on purpose: a user who approves
                    // and then immediately closes the popup has still been
                    // granted a token, and the poll above has just claimed it.
                    if (popup.closed) {
                        clearInterval(interval);
                        return reject(new Error("cancelled"));
                    }
                    if (Date.now() > deadline) {
                        clearInterval(interval);
                        return reject(new Error("timed out"));
                    }
                } catch (err) {
                    clearInterval(interval);
                    reject(err);
                }
            }, 1000)
        });
    } catch (err) {
        if (!popup.closed) popup.close();
        window.focus();
        showPlexError(err?.message === "cancelled" ? form.dataset.msgCancelled : form.dataset.msgFailed);
        return;
    }

    // Only finish here if this window is the one the user is looking at.
    // On a phone the sign-in happens in a whole tab and this invite page is
    // a background tab the browser may still run for a while. Finishing
    // from here would submit in a tab the user cannot see and, worse, close
    // the callback tab they ARE looking at, which on Safari drops them onto
    // whatever tab it surfaces next. The visible callback tab finishes
    // instead; leave it to it.
    if (document.visibilityState !== "visible") return;

    // Only one of us may redeem the invite. If the callback page got there
    // first it is already submitting, so leave it to finish.
    if (!(await plexOAuthClaim("opener"))) return;
    plexOAuthClear();

    if (!popup.closed) popup.close();
    window.focus();

    document.querySelector("#token").value = authToken;
    form.submit();
}

form?.querySelector('[data-plex-join]')?.addEventListener('click', () => {
    oauth();
});

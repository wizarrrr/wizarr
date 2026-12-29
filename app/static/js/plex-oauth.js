// Shared state for the Plex OAuth sign-in flow.
//
// Signing in happens on app.plex.tv in a second window, so two contexts can end
// up racing to finish the same join: the invite page that opened it, and the
// /plex/callback page that Plex forwards that window back to. The invite page
// stays the authority for as long as it is alive; the callback page only takes
// over when it is not, which is the normal outcome on mobile where the second
// window is a background tab the OS is free to freeze or discard.
//
// State lives in localStorage rather than sessionStorage because the two
// contexts are separate tabs and sessionStorage is per-tab.
//
// plexOAuthHeaders(), plexOAuthPin() and plexOAuthUrl() start a sign-in. The invite page
// (js/pages/plex-join.js) and the setup wizard (js/pages/setup.js) use them.
// They need js/vendor/bowser.min.js for the browser name.

const WIZARR_PLEX_OAUTH_KEY = "wizarr.plexOAuth";

function plexOAuthRead() {
    try {
        return JSON.parse(localStorage.getItem(WIZARR_PLEX_OAUTH_KEY)) || null;
    } catch (e) {
        return null;
    }
}

function plexOAuthWrite(state) {
    try {
        localStorage.setItem(WIZARR_PLEX_OAUTH_KEY, JSON.stringify(state));
    } catch (e) {
        // Storage can be unavailable (private mode, storage disabled). The flow
        // still works in the window that started it, it just is not resumable.
    }
}

function plexOAuthClear() {
    try {
        localStorage.removeItem(WIZARR_PLEX_OAUTH_KEY);
    } catch (e) {
        /* nothing to clean up */
    }
}

// Mark this context as the one finishing the join. Resolves false when the
// other context claimed it first, so only one POST /join is ever sent.
//
// localStorage has no compare-and-swap, so a plain read-modify-write can let
// both contexts pass the "is it claimed?" check and each believe it won. The
// claim is therefore two-phase: write a token unique to this call, wait a
// beat for a concurrent writer to overwrite it, then re-read and proceed only
// if our own token survived. The last write wins, and both contexts agree on
// who that was.
function plexOAuthClaim(who) {
    const state = plexOAuthRead();
    // No stored state means storage is unavailable, so there is no second
    // context to coordinate with and the caller is the only one who can finish.
    if (!state) return Promise.resolve(true);
    if (state.claimedBy && state.claimedBy !== who) {
        return Promise.resolve(false);
    }
    const token = who + ":" + Math.random().toString(36).slice(2);
    state.claimedBy = who;
    state.claimToken = token;
    plexOAuthWrite(state);
    return new Promise((resolve) => {
        setTimeout(function () {
            const confirmed = plexOAuthRead();
            // State gone mid-claim means the other context finished and
            // cleared it; anything but our own token still standing is a loss.
            resolve(!!confirmed && confirmed.claimToken === token);
        }, 75);
    });
}

// Ask plex.tv whether the pin has been linked yet. Resolves to the auth token,
// or null while the user is still signing in.
async function plexOAuthPollToken(state) {
    const resp = await fetch(`https://plex.tv/api/v2/pins/${state.pinId}`, {
        headers: {
            Accept: "application/json",
            "X-Plex-Client-Identifier": state.clientId,
        },
    }).then((r) => r.json());

    if (resp && resp.errors && resp.errors.length) {
        throw new Error(resp.errors[0].message || "Plex rejected the sign-in.");
    }
    return (resp && resp.authToken) || null;
}

// nanoid package, for generating client-identifier in plexHeaders
const plexOAuthNanoid = (t = 21) => crypto.getRandomValues(new Uint8Array(t)).reduce(((t, e) => t += (e &= 63) < 36 ? e.toString(36) : e < 62 ? (e - 26).toString(36).toUpperCase() : e > 62 ? "-" : "_"), "");

// The headers of the requests to plex.tv, with a new client identifier.
function plexOAuthHeaders() {
    const browser = window.bowser.getParser(window.navigator.userAgent);
    return {
        Accept: 'application/json',
        'X-Plex-Product': 'Wizarr',
        'X-Plex-Version': 'Plex OAuth',
        'X-Plex-Client-Identifier': plexOAuthNanoid(),
        'X-Plex-Model': 'Plex OAuth',
        'X-Plex-Platform': browser.getBrowserName(),
        'X-Plex-Platform-Version': browser.getBrowserVersion(),
        'X-Plex-Device': browser.getOSName(),
        'X-Plex-Device-Name': `${browser.getBrowserName()} (Wizarr)`,
        'X-Plex-Device-Screen-Resolution': `${window.screen.width}x${window.screen.height}`,
    };
}

// Ask plex.tv for a new PIN. Resolves to the PIN ({id, code}), or rejects;
// plexOAuthPollToken() gives its token after the sign-in.
//
// The sign-in page shows the product of the PIN. *product* (optional) is the
// name for that page. It goes in the address, where it wins over the header:
// fetch() throws for a header with an emoji or a letter such as "Č". A name
// must never stop a sign-in, so a request that fails with the name is sent
// one time again without it.
async function plexOAuthPin(headers, product) {
    async function request(name) {
        const resp = await fetch(`https://plex.tv/api/v2/pins?strong=true${name}`, {
            method: "POST",
            headers: headers
        });
        if (!resp.ok) throw new Error(`Plex answered with the status ${resp.status}.`);
        const pin = await resp.json();
        if (!pin?.id || !pin.code) throw new Error("Plex gave no PIN.");
        return pin;
    }

    if (product) {
        try {
            return await request(`&X-Plex-Product=${encodeURIComponent(product)}`);
        } catch (e) {
            /* try again without the name */
        }
    }
    return request("");
}

// The URL of the Plex sign-in page for *pin*. Plex sends the browser to
// *forwardUrl* when the user is done (optional).
function plexOAuthUrl(pin, headers, forwardUrl) {
    const params = new URLSearchParams({
        clientID: headers['X-Plex-Client-Identifier'],
        'context[device][product]': headers['X-Plex-Product'],
        'context[device][version]': headers['X-Plex-Version'],
        'context[device][platform]': headers['X-Plex-Platform'],
        'context[device][platformVersion]': headers['X-Plex-Platform-Version'],
        'context[device][device]': headers['X-Plex-Device'],
        'context[device][deviceName]': headers['X-Plex-Device-Name'],
        'context[device][model]': headers['X-Plex-Model'],
        'context[device][screenResolution]': headers['X-Plex-Device-Screen-Resolution'],
        'context[device][layout]': 'desktop',
        code: pin.code,
    });
    if (forwardUrl) params.set('forwardUrl', forwardUrl);
    return `https://app.plex.tv/auth/#!?${params}`;
}

/**
 * Page module of step 2 of the setup wizard (setup/server.html).
 *
 * - "Sign in with Plex" ([data-plex-signin]) opens the Plex sign-in in a
 *   pop-up and puts the token in the Plex token field (#api_key_plex). It
 *   uses the helpers of js/plex-oauth.js (and js/vendor/bowser.min.js).
 *   Texts come from the data-msg-* attributes of the button.
 * - The name field shows the name of the chosen server type as its
 *   placeholder: an empty name gets that name (data-label of the radios).
 *   The URL field shows an example address of the type (data-url-example).
 */
const PIN_TIMEOUT_MS = 5 * 60 * 1000;

const form = document.getElementById('setup-server-form');
const button = document.querySelector('[data-plex-signin]');
const statusText = document.getElementById('plex-signin-status');
const tokenField = document.getElementById('api_key_plex');
const nameField = document.getElementById('server_name');
const urlField = document.getElementById('server_url');

function showStatus(message) {
    if (statusText) statusText.textContent = message || '';
}

// Poll the PIN until it has a token. Rejects when the pop-up closes first,
// after PIN_TIMEOUT_MS, or on an error of plex.tv.
function waitForToken(pin, headers, popup) {
    const state = { pinId: pin.id, clientId: headers['X-Plex-Client-Identifier'] };
    const deadline = Date.now() + PIN_TIMEOUT_MS;
    return new Promise((resolve, reject) => {
        const interval = setInterval(async () => {
            try {
                const token = await plexOAuthPollToken(state);
                if (token) {
                    clearInterval(interval);
                    resolve(token);
                } else if (popup.closed) {
                    clearInterval(interval);
                    reject(new Error('cancelled'));
                } else if (Date.now() > deadline) {
                    clearInterval(interval);
                    reject(new Error('timed out'));
                }
            } catch (error) {
                clearInterval(interval);
                reject(error);
            }
        }, 1000);
    });
}

async function signInWithPlex() {
    const texts = button.dataset;
    showStatus('');
    // Open the window in the click, so that the pop-up blocker allows it.
    const popup = window.open('', 'Plex', 'width=600, height=700, toolbar=no, menubar=no');
    if (!popup) {
        showStatus(texts.msgBlocked);
        return;
    }
    button.disabled = true;
    try {
        const headers = plexOAuthHeaders();
        const pin = await plexOAuthPin(headers);
        popup.location.href = plexOAuthUrl(pin, headers);
        const token = await waitForToken(pin, headers, popup);
        tokenField.value = token;
        showStatus(texts.msgDone);
    } catch (error) {
        showStatus(error?.message === 'cancelled' ? texts.msgCancelled : texts.msgFailed);
    } finally {
        if (!popup.closed) popup.close();
        window.focus();
        button.disabled = false;
    }
}

button?.addEventListener('click', signInWithPlex);

function showTypeName(radio) {
    if (!radio?.checked) return;
    if (nameField) nameField.placeholder = radio.dataset.label || '';
    if (urlField) urlField.placeholder = radio.dataset.urlExample || '';
}

function showCheckedTypeName() {
    showTypeName(form?.querySelector('[name="server_type"]:checked'));
}

form?.addEventListener('change', (event) => {
    if (event.target.name === 'server_type') showTypeName(event.target);
});
showCheckedTypeName();
// After Back or a reload, the browser restores the chosen type later.
window.addEventListener('pageshow', showCheckedTypeName);

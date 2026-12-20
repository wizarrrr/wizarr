/**
 * Page module of the admin profile (profile.html and the templates of
 * settings/passkeys/). admin.html loads it one time; the profile comes
 * later with htmx.
 *
 * - passkeyManager: Alpine component of the passkey card. The server
 *   refuses passkeys over plain HTTP, so the card knows the protocol.
 * - The registration step ([data-passkey-register], passkey_register.html)
 *   asks the browser for a new passkey and sends it to the server. Texts
 *   come from its data-msg-* attributes; the options from a JSON script.
 */
function register() {
    window.Alpine.data('passkeyManager', function () {
        return {
            https: window.location.protocol === 'https:',
        };
    });
}

if (window.Alpine) register();
else document.addEventListener('alpine:init', register);

function base64urlToBytes(base64url) {
    const padded = base64url + '==='.slice(0, (4 - (base64url.length % 4)) % 4);
    const binary = atob(padded.replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}

function bytesToBase64url(buffer) {
    const binary = Array.from(new Uint8Array(buffer), (byte) => String.fromCharCode(byte)).join('');
    return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=/g, '');
}

function showError(step, message) {
    step.querySelector('[data-passkey-progress]').hidden = true;
    step.querySelector('[data-passkey-error-text]').textContent = message;
    step.querySelector('[data-passkey-error]').hidden = false;
    step.querySelector('[data-passkey-retry]').hidden = false;
}

async function registerPasskey(step) {
    const texts = step.dataset;
    if (!window.PublicKeyCredential || !navigator.credentials) {
        showError(step, texts.msgUnsupported);
        return;
    }

    const options = JSON.parse(step.querySelector('[data-passkey-options]').textContent);
    options.challenge = base64urlToBytes(options.challenge);
    options.user.id = base64urlToBytes(options.user.id);
    options.excludeCredentials = (options.excludeCredentials || []).map((credential) => ({
        ...credential,
        id: base64urlToBytes(credential.id),
    }));

    let result;
    try {
        const credential = await navigator.credentials.create({ publicKey: options });
        // The server expects the same base64url value in id and rawId.
        const credentialId = bytesToBase64url(credential.rawId);
        const response = await fetch('/webauthn/register/complete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                name: texts.name,
                credential: {
                    id: credentialId,
                    rawId: credentialId,
                    response: {
                        clientDataJSON: bytesToBase64url(credential.response.clientDataJSON),
                        attestationObject: bytesToBase64url(credential.response.attestationObject),
                    },
                    type: credential.type,
                },
            }),
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}: ${response.statusText}`);
        result = await response.json();
    } catch (error) {
        showError(step, `${texts.msgIncomplete}: ${error.message}`);
        return;
    }

    if (!result.verified) {
        showError(step, `${texts.msgFailed}: ${result.error || ''}`);
        return;
    }
    step.closest('dialog')?.close();
    window.htmx.ajax('GET', '/webauthn/list', '#passkey-list');
}

// htmx:load comes for each element that htmx adds, so the step starts one
// time when the server sends it.
document.addEventListener('htmx:load', (event) => {
    const step = event.target.matches?.('[data-passkey-register]')
        ? event.target
        : event.target.querySelector?.('[data-passkey-register]');
    if (!step || step.dataset.started) return;
    step.dataset.started = 'true';
    registerPasskey(step);
});

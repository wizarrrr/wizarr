/**
 * Page module of the admin sign-in (login.html): sign in with a passkey,
 * also as the second step after the password. Texts and URLs come from the
 * data-* attributes of [data-passkey-login]. The POST requests get the CSRF
 * token from request-guard.js.
 */
const box = document.querySelector('[data-passkey-login]');
const button = document.getElementById('passkey-login');
const errorBox = document.getElementById('passkey-error');

function base64urlToUint8Array(base64url) {
    const base64 = base64url.replace(/-/g, '+').replace(/_/g, '/');
    const padded = base64.padEnd(base64.length + (4 - base64.length % 4) % 4, '=');
    const binary = atob(padded);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
        bytes[i] = binary.charCodeAt(i);
    }
    return bytes;
}

function uint8ArrayToBase64url(array) {
    // Process in chunks to avoid "Maximum call stack size exceeded" for large arrays
    const chunkSize = 8192;
    let binary = '';
    for (let i = 0; i < array.length; i += chunkSize) {
        const chunk = array.slice(i, i + chunkSize);
        binary += String.fromCharCode.apply(null, chunk);
    }
    const base64 = btoa(binary);
    return base64.replace(/\+/g, '-').replace(/\//g, '_').replace(/=/g, '');
}

async function signInWithPasskey() {
    const texts = box.dataset;

    // Begin authentication (usernameless)
    const beginResponse = await fetch(texts.beginUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
    });
    if (!beginResponse.ok) {
        const error = await beginResponse.json();
        throw new Error(error.error || texts.errorFailed);
    }

    const options = await beginResponse.json();

    // Convert base64url to Uint8Array for WebAuthn API
    options.challenge = base64urlToUint8Array(options.challenge);
    if (options.allowCredentials) {
        options.allowCredentials = options.allowCredentials.map(cred => ({
            ...cred,
            id: base64urlToUint8Array(cred.id),
        }));
    }

    const credential = await navigator.credentials.get({ publicKey: options });

    // The webauthn library expects both id and rawId to be the same base64url value
    const credentialId = uint8ArrayToBase64url(new Uint8Array(credential.rawId));

    const completeResponse = await fetch(texts.completeUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            credential: {
                id: credentialId,
                rawId: credentialId,
                response: {
                    clientDataJSON: uint8ArrayToBase64url(new Uint8Array(credential.response.clientDataJSON)),
                    authenticatorData: uint8ArrayToBase64url(new Uint8Array(credential.response.authenticatorData)),
                    signature: uint8ArrayToBase64url(new Uint8Array(credential.response.signature)),
                    userHandle: credential.response.userHandle ? uint8ArrayToBase64url(new Uint8Array(credential.response.userHandle)) : null,
                },
                type: credential.type,
                transports: credential.response.getTransports ? credential.response.getTransports() : [],
            },
        }),
    });
    if (!completeResponse.ok) {
        const error = await completeResponse.json();
        throw new Error(error.error || texts.errorFailed);
    }

    const result = await completeResponse.json();
    if (!result.verified || !result.redirect) {
        throw new Error(texts.errorFailed);
    }

    // For 2FA completion, a POST request completes the login
    if (result.redirect.includes('complete-2fa')) {
        const completeLoginResponse = await fetch(result.redirect, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
        });
        if (!completeLoginResponse.ok) {
            throw new Error(texts.error2fa);
        }
        window.location.href = texts.homeUrl;
    } else {
        window.location.href = result.redirect;
    }
}

if (box && button) {
    const label = button.querySelector('span');
    const defaultLabel = label.textContent;

    button.addEventListener('click', async () => {
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        label.textContent = box.dataset.busyLabel;
        errorBox.hidden = true;
        try {
            await signInWithPasskey();
        } catch (error) {
            console.error('Passkey authentication failed:', error);
            errorBox.textContent = error.message || box.dataset.errorGeneric;
            errorBox.hidden = false;
        } finally {
            button.disabled = false;
            button.removeAttribute('aria-busy');
            label.textContent = defaultLabel;
        }
    });
}

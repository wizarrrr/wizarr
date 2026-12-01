/*
 * Request guard (loaded in the <head> of base.html, before the other scripts).
 *
 * 1. Adds the CSRF token (the "csrf-token" meta tag) as the X-CSRFToken header
 *    to each state-changing htmx request and same-origin fetch() call. Plain
 *    HTML forms send the token in a hidden "csrf_token" field instead.
 * 2. Shows a banner when the server refuses an htmx request (stale CSRF token
 *    or rate limit). htmx does not swap a 4xx response, so without the banner
 *    the click has no visible result.
 */
(function () {
    'use strict';

    var SAFE_METHODS = /^(GET|HEAD|OPTIONS|TRACE)$/i;
    var HEADER = 'X-CSRFToken';

    function csrfToken() {
        var meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute('content') : '';
    }

    // Never send the token to another origin (for example plex.tv).
    function isSameOrigin(url) {
        try {
            return new URL(url, window.location.href).origin === window.location.origin;
        } catch (e) {
            return false;
        }
    }

    function needsToken(method, url) {
        return !SAFE_METHODS.test(method || 'GET') && isSameOrigin(url);
    }

    window.wizarrCsrfToken = csrfToken;

    // htmx: hx-post, hx-put, hx-patch, hx-delete and htmx.ajax().
    document.addEventListener('htmx:configRequest', function (event) {
        var detail = event.detail;
        if (needsToken(detail.verb, detail.path)) {
            detail.headers[HEADER] = csrfToken();
        }
    });

    // fetch(): the passkey calls, the wizard step reorder and the others.
    if (window.fetch) {
        var nativeFetch = window.fetch;
        window.fetch = function (input, init) {
            var isRequest = typeof Request !== 'undefined' && input instanceof Request;
            var method = (init && init.method) || (isRequest ? input.method : 'GET');
            var url = isRequest ? input.url : String(input);
            if (needsToken(method, url)) {
                var headers = new Headers((init && init.headers) || (isRequest ? input.headers : undefined));
                if (!headers.has(HEADER)) {
                    headers.set(HEADER, csrfToken());
                }
                init = Object.assign({}, init, { headers: headers });
            }
            return nativeFetch.call(this, input, init);
        };
    }

    function showBanner(text, offerReload) {
        var old = document.getElementById('request-guard-banner');
        if (old) {
            old.remove();
        }
        var banner = document.createElement('div');
        banner.id = 'request-guard-banner';
        banner.setAttribute('role', 'alert');
        banner.style.cssText = 'position:fixed;top:1rem;left:50%;transform:translateX(-50%);' +
            'z-index:9999;max-width:36rem;width:calc(100% - 2rem);padding:0.75rem 1rem;' +
            'border-radius:0.5rem;background:#fef2f2;color:#991b1b;border:1px solid #fecaca;' +
            'box-shadow:0 4px 12px rgba(0,0,0,0.15);font-size:0.875rem;display:flex;' +
            'gap:0.75rem;align-items:center;';

        var message = document.createElement('span');
        message.style.flex = '1';
        message.textContent = text;
        banner.appendChild(message);

        function addButton(label, name, onClick) {
            var button = document.createElement('button');
            button.type = 'button';
            button.textContent = label;
            button.setAttribute('aria-label', name);
            button.title = name;
            button.style.cssText = 'font-weight:600;text-decoration:underline;background:none;border:0;color:inherit;cursor:pointer;';
            button.addEventListener('click', onClick);
            banner.appendChild(button);
        }

        if (offerReload) {
            addButton('\u21bb', 'Reload', function () { window.location.reload(); });
        }
        addButton('\u2715', 'Close', function () { banner.remove(); });
        document.body.appendChild(banner);
    }

    document.addEventListener('htmx:responseError', function (event) {
        var xhr = event.detail.xhr;
        var kind = xhr && xhr.getResponseHeader('X-Wizarr-Request-Error');
        if (!kind) {
            return;
        }
        // The server sends the (translated) message as a small HTML fragment.
        // Read it as text only.
        var doc = new DOMParser().parseFromString(xhr.responseText || '', 'text/html');
        var text = (doc.body.textContent || '').trim();
        if (text) {
            showBanner(text, kind === 'csrf');
        }
    });
})();

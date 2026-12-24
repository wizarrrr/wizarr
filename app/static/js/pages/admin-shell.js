/**
 * The admin shell (admin.html): marks the current section in the sidebar,
 * opens the deep links of the person page (#user/<id>), handles Back and
 * Forward, closes the phone drawer after a navigation and names the state
 * of the theme toggle.
 */
const content = () => document.getElementById('content');

// A link is current when the URL hash is one of its data-nav-match values,
// or starts with a value that ends with "/" (for example "#user/").
function isCurrent(link, hash) {
    return link.dataset.navMatch.split(' ').some((match) =>
        match.endsWith('/') ? hash.startsWith(match) : hash === match);
}

function highlightNav() {
    const hash = window.location.hash || '#';
    document.querySelectorAll('.nav-btn[data-nav-match]').forEach((link) => {
        if (isCurrent(link, hash)) link.setAttribute('aria-current', 'page');
        else link.removeAttribute('aria-current');
    });
}

// The phone drawer is modal: while it is open, the page behind it is inert
// (no focus, no clicks), the focus goes into the drawer, and on close it
// goes back to the menu button. On large screens the sidebar is a column.
const drawer = () => document.querySelector('#admin-shell > aside');
const phone = window.matchMedia('(max-width: 63.98rem)');
let drawerOpen = false;

function applyDrawer(open) {
    if (open === drawerOpen) return;
    drawerOpen = open;
    const panel = drawer();
    document.querySelectorAll('#admin-shell > header, #admin-shell > a[data-skip-link], #main')
        .forEach((element) => { element.inert = open; });
    if (open) {
        panel.setAttribute('role', 'dialog');
        panel.setAttribute('aria-modal', 'true');
        panel.querySelector('a[href], button')?.focus();
    } else {
        panel.removeAttribute('role');
        panel.removeAttribute('aria-modal');
        const active = document.activeElement;
        if (!active || active === document.body || panel.contains(active)) {
            document.getElementById('menu-button')?.focus();
        }
    }
}

function watchDrawer() {
    const panel = drawer();
    if (!panel) return;
    new MutationObserver(() => applyDrawer(panel.dataset.open === 'true' && phone.matches))
        .observe(panel, { attributes: true, attributeFilter: ['data-open'] });
}

function closeDrawer() {
    const shell = document.getElementById('admin-shell');
    if (shell && window.Alpine) window.Alpine.$data(shell).close?.();
    applyDrawer(false);
}

// The events that left the drawer for a section: a click on a section link,
// or Back and Forward. They close the drawer at once, and htmx gives the
// event back with the swap that it started (triggeringEvent). Other swaps of
// #content, for example the first load of the page on a slow connection, do
// not touch an open drawer.
const drawerExits = new WeakSet();

function leaveDrawer(event) {
    drawerExits.add(event);
    closeDrawer();
}

function syncThemeToggle() {
    const toggle = document.getElementById('theme-toggle');
    const dark = document.documentElement.classList.contains('dark');
    toggle?.setAttribute('aria-pressed', String(dark));
}

// Many links load into one shared area: a section into #content, a tab of
// Settings into #tab-body. In each area, only the newest request shows its
// answer. htmx runs the requests of two links side by side, and the last
// answer stayed: a late Home replaced People. hx-sync="#content:replace" on
// the links is not usable here: the preload extension also sends a request
// for a link, so the mouse on a second link stopped the navigation. A
// preload has no htmx:beforeSend.
const SHARED_AREAS = '#content, #tab-body';
const newest = new WeakMap();    // area -> its newest request
const overtaken = new WeakMap(); // xhr of an older request -> its tab

// The selected tab of settings/index.html. #content has no tab.
const tabs = (area) => window.Alpine?.$data(area) || {};

// A newer request for the area makes the older one void. A load is
// cancelled. A save goes on, because the server must get it.
function overtake(area) {
    // A loop: after a cancel, htmx starts the request that waits for the
    // same link (a double click).
    while (newest.has(area)) {
        const { xhr, verb, tab } = newest.get(area);
        newest.delete(area);
        overtaken.set(xhr, tab);
        if (verb !== 'get') continue;
        // End as an empty answer: htmx logs a cancelled request as an error.
        xhr.onabort = xhr.onload;
        xhr.abort();
    }
}

document.addEventListener('htmx:beforeSend', (event) => {
    const { target: area, xhr, requestConfig } = event.detail;
    if (!area?.matches(SHARED_AREAS)) return;
    overtake(area);
    newest.set(area, { xhr, verb: requestConfig.verb, tab: tabs(area).selected });
});

// The late answer of a save has status 200 also when the save failed: then
// the form comes back with its errors. The admin must see them.
function saysFailed({ shouldSwap, serverResponse }) {
    return shouldSwap && !!new DOMParser().parseFromString(serverResponse, 'text/html')
        .querySelector('[role="alert"], [aria-invalid="true"]');
}

document.addEventListener('htmx:beforeSwap', (event) => {
    const { target: area, xhr } = event.detail;
    if (!area?.matches(SHARED_AREAS) || !overtaken.has(xhr)) return;
    if (saysFailed(event.detail)) {
        // Go back to the tab of the save, also when a newer tab still loads.
        overtake(area);
        if (overtaken.get(xhr)) tabs(area).selected = overtaken.get(xhr);
    } else {
        event.detail.shouldSwap = false;
    }
});

// Load a section without a link. The source is #content, because htmx keeps
// one queue for each source: without it, the section waited for the other
// requests of <body>.
function loadSection(url, event) {
    overtake(content());
    htmx.ajax('GET', url, { event, source: '#content', target: '#content', swap: 'innerHTML' });
}

// The person page has no hash loader in admin.html: its URL has an ID.
function openPersonLink() {
    const match = window.location.hash.match(/^#user\/(\d+)$/);
    if (match) loadSection('/user/' + match[1]);
}

// The URL of the section of a hash: the loaders of admin.html
// (data-section-hash), the person page, or Home.
function sectionUrl(hash) {
    const person = hash.match(/^#user\/(\d+)$/);
    if (person) return '/user/' + person[1];
    const loader = document.querySelector(`[data-section-hash="${CSS.escape(hash || '#')}"]`)
        || document.querySelector('[data-section-hash="#"]');
    return loader?.getAttribute('hx-get');
}

// One click, one history entry. htmx cancels the click of a link only when
// its href is "#", so for href="#users" the browser also went to the hash:
// two entries for one click. htmx pushes the URL itself (hx-push-url).
document.addEventListener('click', (event) => {
    // The skip link moves the focus only: a hash "#content" in the URL
    // would open Home after a reload.
    if (event.target.closest?.('a[data-skip-link]')) {
        event.preventDefault();
        content()?.focus();
        return;
    }
    const link = event.target.closest?.('a[href^="#"][hx-push-url]');
    if (!link || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    // A link of the drawer (its own @click can close it before this runs),
    // or a link of a dialog over the open drawer ("What's new").
    if (drawerOpen || (phone.matches && drawer()?.contains(link))) leaveDrawer(event);
});

// Back and Forward. htmx keeps one page snapshot for each path, and all
// sections have the path /admin (only the hash changes), so its restore
// showed the wrong section. Load the section of the hash instead. This
// module runs before htmx starts (DOMContentLoaded), so this listener comes
// before the popstate handler of htmx and can stop it.
window.addEventListener('popstate', (event) => {
    if (!content()) return;
    event.stopImmediatePropagation();
    if (drawerOpen) leaveDrawer(event);
    const url = sectionUrl(window.location.hash);
    if (url) loadSection(url, event);
    highlightNav();
});

// A section that the server does not find (a deleted person, an old link)
// left #content empty: show the "not found" text of admin.html instead.
document.addEventListener('htmx:responseError', (event) => {
    if (event.detail?.target !== content() || event.detail.xhr?.status !== 404) return;
    if (overtaken.has(event.detail.xhr)) return;
    const message = document.getElementById('section-not-found');
    if (!message) return;
    content().replaceChildren(message.content.cloneNode(true));
    htmx.process(content());
});

window.addEventListener('hashchange', highlightNav);
// A swap of #content removes the element with the focus when the user
// pressed Enter on a link inside it (a People tab, a name): the focus went
// to <body>, and a keyboard user started again at the top of the page.
// Move it to the heading of the new section, also after a link of the
// phone drawer (*force*). After the first load of the page the focus stays
// at the start (the skip link comes first). An open drawer keeps the focus.
let focusWasInContent = false;
document.addEventListener('htmx:beforeSwap', (event) => {
    if (event.detail?.target === content()) {
        focusWasInContent = content().contains(document.activeElement);
    }
});

function focusSection(force = false) {
    const active = document.activeElement;
    const lost = focusWasInContent && (!active || active === document.body);
    focusWasInContent = false;
    if (drawerOpen || (!force && !lost)) return;
    const heading = content().querySelector('h1');
    if (heading && !heading.hasAttribute('tabindex')) {
        heading.setAttribute('tabindex', '-1');
        heading.classList.add('outline-none');
    }
    (heading || content()).focus({ preventScroll: true });
}

document.addEventListener('htmx:afterSwap', (event) => {
    if (event.detail?.target !== content()) return;
    highlightNav();
    focusSection(drawerExits.has(event.detail.requestConfig?.triggeringEvent));
});
new MutationObserver(syncThemeToggle).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['class'],
});

highlightNav();
syncThemeToggle();
openPersonLink();
watchDrawer();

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

function closeDrawer() {
    const shell = document.getElementById('admin-shell');
    if (shell && window.Alpine) window.Alpine.$data(shell).close?.();
}

function syncThemeToggle() {
    const toggle = document.getElementById('theme-toggle');
    const dark = document.documentElement.classList.contains('dark');
    toggle?.setAttribute('aria-pressed', String(dark));
}

// The person page has no hash loader in admin.html: its URL has an ID.
function openPersonLink() {
    const match = window.location.hash.match(/^#user\/(\d+)$/);
    if (match) htmx.ajax('GET', '/user/' + match[1], { target: '#content', swap: 'innerHTML' });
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
    const link = event.target.closest?.('a[href^="#"][hx-push-url]');
    if (!link || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
});

// Back and Forward. htmx keeps one page snapshot for each path, and all
// sections have the path /admin (only the hash changes), so its restore
// showed the wrong section. Load the section of the hash instead. This
// module runs before htmx starts (DOMContentLoaded), so this listener comes
// before the popstate handler of htmx and can stop it.
window.addEventListener('popstate', (event) => {
    if (!content()) return;
    event.stopImmediatePropagation();
    const url = sectionUrl(window.location.hash);
    if (url) htmx.ajax('GET', url, { target: '#content', swap: 'innerHTML' });
    highlightNav();
});

window.addEventListener('hashchange', highlightNav);
// A swap of #content removes the element with the focus when the user
// pressed Enter on a link inside it (a People tab, a name): the focus went
// to <body>, and a keyboard user started again at the top of the page.
// Move it to the heading of the new section.
function focusSection() {
    const active = document.activeElement;
    if (active && active !== document.body && document.contains(active)) return;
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
    closeDrawer();
    focusSection();
});
new MutationObserver(syncThemeToggle).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['class'],
});

highlightNav();
syncThemeToggle();
openPersonLink();

/**
 * The admin shell (admin.html): marks the current section in the sidebar,
 * opens the deep links of the person page (#user/<id>), closes the phone
 * drawer after a navigation and names the state of the theme toggle.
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

window.addEventListener('hashchange', highlightNav);
document.addEventListener('htmx:afterSwap', (event) => {
    if (event.detail.target !== content()) return;
    highlightNav();
    closeDrawer();
});
new MutationObserver(syncThemeToggle).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['class'],
});

highlightNav();
syncThemeToggle();
openPersonLink();

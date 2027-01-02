/**
 * The create-invite sheet (modals/invite_content.html).
 *
 * - inviteForm: the selected servers (the "Create Invitation" button stays
 *   off until one is selected), the chosen expiry and the live preview.
 * - The library picker of a server loads one time (POST /invite/scan-libraries);
 *   its hx-trigger asks isLibraryDropdownLoaded() before each click.
 * - When the server refuses the form, its error shows above the form.
 */
function register() {
    window.Alpine.data('inviteForm', () => ({
        servers: [],
        expires: '',
        init() {
            const form = this.$el;
            this.servers = Array.from(form.querySelectorAll('input[name="server_ids"]:checked'), (box) => box.value);
            this.expires = form.querySelector('input[name="expires"]:checked')?.value || '';
        },
        has(id) {
            return this.servers.includes(String(id));
        },
        get expiresText() {
            const radio = this.$root.querySelector(`input[name="expires"][value="${this.expires}"]`);
            return radio ? radio.dataset.preview : '';
        },
    }));
}

if (window.Alpine) register();
else document.addEventListener('alpine:init', register);

window.isLibraryDropdownLoaded = function (id) {
    return document.getElementById(id)?.dataset.loaded === 'true';
};

// The answer to a wrong form has status 400, and htmx does not show such an
// answer by itself. It is a new sheet with the error. Take only the error: the
// form keeps the servers, the libraries and the texts of the admin.
document.addEventListener('htmx:beforeSwap', (event) => {
    const { target, xhr } = event.detail;
    if (target?.id !== 'inviteModalContent' || xhr.status !== 400) return;
    // request-guard.js shows the other errors with this status.
    if (xhr.getResponseHeader('X-Wizarr-Request-Error')) return;
    event.detail.shouldSwap = true;
    event.detail.isError = false;
    event.detail.target = document.getElementById('invite-error');
    event.detail.selectOverride = '#invite-error > *';
});

document.addEventListener('htmx:afterSwap', (event) => {
    if (event.detail?.target?.id === 'invite-error') {
        // The button is at the end of the sheet, the error at the start.
        event.detail.target.scrollIntoView({ block: 'center' });
        return;
    }
    // A history restore has no target.
    const menu = event.detail?.target?.closest?.('[id^="libMenu"]');
    if (menu && event.detail.target.classList.contains('dropdown-content')) {
        menu.dataset.loaded = 'true';
    }
});

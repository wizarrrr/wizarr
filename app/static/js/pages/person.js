/**
 * The person page (admin/user.html).
 *
 * - expiryForm: the "1 week", "1 month" and "Never" presets set the date
 *   field and save.
 * - deleteAccounts: the "Delete from ALL servers" box of the delete dialog.
 * - A permission switch that the server refuses goes back to its old state.
 * - The server sends "usersRemoved" when all accounts are gone: the page goes
 *   back to People. When a server kept an account, the dialog stays open and
 *   shows it (_partials/delete_failed.html). The page behind it can be old
 *   then, so it loads again when that dialog closes.
 */
function localInput(date) {
    const pad = (n) => String(n).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
        + `T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function register() {
    window.Alpine.data('expiryForm', () => ({
        preset(days) {
            const input = this.$root.querySelector('input[name="expires"]');
            if (days === null) input.value = '';
            else input.value = localInput(new Date(Date.now() + days * 86400000));
            this.$root.requestSubmit();
        },
    }));

    window.Alpine.data('deleteAccounts', () => ({
        selected: [],
        ids() {
            return Array.from(this.$root.querySelectorAll('input[name="server_accounts"]'), (box) => box.value);
        },
        get all() {
            return this.selected.length > 0 && this.selected.length === this.ids().length;
        },
        set all(value) {
            this.selected = value ? this.ids() : [];
        },
    }));
}

if (window.Alpine) register();
else document.addEventListener('alpine:init', register);

document.addEventListener('htmx:responseError', (event) => {
    const form = event.detail.elt.closest?.('[data-permission-form]');
    const box = form?.querySelector('input[role="switch"]');
    if (box) box.checked = !box.checked;
});

const keptPerson = () => document.querySelector('#delete-user-dialog [data-kept-person]');

document.addEventListener('usersRemoved', () => {
    if (!document.getElementById('person-page')) return;
    // The dialog closes now: do not load the person again.
    keptPerson()?.removeAttribute('data-kept-person');
    history.pushState(null, '', '#users');
    htmx.ajax('GET', '/users', { target: '#content', swap: 'innerHTML' });
});

// "close" does not bubble, so listen in the capture phase.
document.addEventListener('close', (event) => {
    if (event.target.id !== 'delete-user-dialog') return;
    const id = keptPerson()?.dataset.keptPerson;
    if (!id) return;
    // The address can have the ID of an account that is gone.
    history.replaceState(null, '', `#user/${id}`);
    htmx.ajax('GET', `/user/${id}`, { target: '#content', swap: 'innerHTML' });
}, true);

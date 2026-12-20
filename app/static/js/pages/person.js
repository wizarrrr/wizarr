/**
 * The person page (admin/user.html).
 *
 * - expiryForm: the "1 week", "1 month" and "Never" presets set the date
 *   field and save.
 * - deleteAccounts: the "Delete from ALL servers" box of the delete dialog.
 * - A permission switch that the server refuses goes back to its old state.
 * - After a delete, the page goes back to People.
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

document.addEventListener('htmx:afterRequest', (event) => {
    const form = event.detail.elt;
    if (!event.detail.successful || !form.matches?.('form[data-person-delete]')) return;
    form.closest('dialog')?.close();
    history.pushState(null, '', '#users');
    htmx.ajax('GET', '/users', { target: '#content', swap: 'innerHTML' });
});

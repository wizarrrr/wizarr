/**
 * People (admin/_people.html and its tabs).
 *
 * - memberSelection: the number of selected members, for the bulk bar.
 * - copyLink: copies the invitation link (data-path) with the public address
 *   (data-base). Without one, with the address of the page, as the admin sees
 *   it.
 * - An error of a members table request shows its text in #error_message.
 */
function register() {
    window.Alpine.data('memberSelection', () => ({
        count: 0,
        init() {
            const update = () => {
                this.count = this.$root.querySelectorAll('.link-check:checked').length;
            };
            this.$root.addEventListener('change', update);
            this.$root.addEventListener('htmx:afterSwap', update);
        },
    }));

    window.Alpine.data('copyLink', () => ({
        copied: false,
        copy() {
            const { base, path } = this.$root.dataset;
            const url = (base || window.location.origin) + path;
            window.copyToClipboard(url, (ok) => {
                if (!ok) return;
                this.copied = true;
                setTimeout(() => {
                    this.copied = false;
                }, 2000);
            });
        },
    }));
}

if (window.Alpine) register();
else document.addEventListener('alpine:init', register);

document.addEventListener('htmx:responseError', (event) => {
    const message = document.getElementById('error_message');
    if (!message || event.detail.target?.id !== 'user_table') return;
    message.hidden = false;
    message.textContent = event.detail.xhr.status === 429
        ? message.dataset.rateLimit
        : message.dataset.error;
});

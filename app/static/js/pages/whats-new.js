/**
 * The "What's new" dialog of the admin shell (whats_new/dialog.html).
 *
 * - whatsNew: one card at a time. Previous, Next, the dots, the arrow keys
 *   and a swipe on phones change the card.
 * - Each close of the dialog (Got it, Esc, the close button, Show me)
 *   posts the edition to data-seen-url, so that the dialog does not open
 *   by itself again, also not in another browser.
 * - Show me loads a section into #content: the focus then goes to its
 *   heading. After the account menu, the focus goes back to the menu.
 */
const SWIPE = 48;

function register() {
    window.Alpine.data('whatsNew', () => ({
        step: 0,
        count: 0,
        touch: null,
        init() {
            this.count = this.$root.querySelectorAll('[data-step]').length;
            // The arrow keys listen on the <dialog>: a click on a part that
            // takes no focus (the title) moves the focus to the dialog.
            this.dialog = this.$root.closest('dialog');
            this.onKeydown = (event) => {
                if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
                if (event.key === 'ArrowRight') this.arrow(event, 1);
                else if (event.key === 'ArrowLeft') this.arrow(event, -1);
            };
            this.dialog?.addEventListener('keydown', this.onKeydown);
        },
        // The account menu loads the cards again: remove the old listener.
        destroy() {
            this.dialog?.removeEventListener('keydown', this.onKeydown);
        },
        go(step) {
            this.step = Math.max(0, Math.min(step, this.count - 1));
            // A disabled button loses the focus.
            this.$nextTick(() => {
                const active = document.activeElement;
                if (active?.disabled) (active === this.$refs.next ? this.$refs.done : this.$refs.next).focus();
            });
        },
        // direction: 1 is forward. In right-to-left languages, forward is the left.
        arrow(event, direction) {
            event.preventDefault();
            this.go(this.step + (document.dir === 'rtl' ? -direction : direction));
        },
        slides: {
            ['@touchstart.passive'](event) {
                this.touch = { x: event.touches[0].clientX, y: event.touches[0].clientY };
            },
            ['@touchend'](event) {
                if (!this.touch) return;
                const dx = event.changedTouches[0].clientX - this.touch.x;
                const dy = event.changedTouches[0].clientY - this.touch.y;
                this.touch = null;
                if (Math.abs(dx) < SWIPE || Math.abs(dx) < Math.abs(dy)) return;
                // A swipe to the start side shows the next card.
                const toStart = document.dir === 'rtl' ? dx > 0 : dx < 0;
                this.go(this.step + (toStart ? 1 : -1));
            },
        },
        back: {
            [':disabled']() {
                return this.step === 0;
            },
            ['@click']() {
                this.go(this.step - 1);
            },
        },
        next: {
            [':disabled']() {
                return this.step === this.count - 1;
            },
            ['@click']() {
                this.go(this.step + 1);
            },
        },
        dot(index) {
            return {
                [':aria-current']: () => (this.step === index ? 'step' : false),
                ['@click']: () => this.go(index),
            };
        },
    }));
}

if (window.Alpine) register();
else document.addEventListener('alpine:init', register);

const dialog = document.getElementById('whats-new');

// The loader of admin.html opens the dialog by itself only when no other
// dialog is open (the create-invite sheet, a confirm), also when one opened
// during the request. Else nothing opens and nothing is recorded: the next
// full page load tries again.
// htmx fires beforeSwap on the target: requestConfig.elt is the loader.
function waitForTheNextPage(event) {
    return event.detail?.requestConfig?.elt?.id === 'whats-new-loader'
        && document.querySelector('dialog[open]:not(#whats-new)') !== null;
}

document.addEventListener('htmx:beforeRequest', (event) => {
    if (waitForTheNextPage(event)) event.preventDefault();
});

document.addEventListener('htmx:beforeSwap', (event) => {
    if (waitForTheNextPage(event)) event.detail.shouldSwap = false;
});
let focusSection = false;
let returnTo = null;

document.addEventListener('click', (event) => {
    const opener = event.target.closest?.('[data-whats-new-return]');
    if (opener) returnTo = document.getElementById(opener.dataset.whatsNewReturn);
});

dialog?.addEventListener('click', (event) => {
    const show = event.target.closest('[data-whats-new-show]');
    if (!show) return;
    focusSection = show.dataset.whatsNewShow === '#content';
    returnTo = null;
}, true);

dialog?.addEventListener('close', () => {
    const content = dialog.querySelector('[data-edition]');
    if (content?.hasAttribute('data-pending')) {
        content.removeAttribute('data-pending');
        // keepalive: the request ends also when Show me opens another page.
        fetch(content.dataset.seenUrl, {
            method: 'POST',
            keepalive: true,
            body: new URLSearchParams({ edition: content.dataset.edition }),
        });
    }
    const target = returnTo;
    returnTo = null;
    if (target && focusLost()) target.focus();
});

// The focus is on nothing, or on an element that is hidden now (the closed
// dialog, the closed account menu).
function focusLost() {
    const active = document.activeElement;
    return !active || active === document.body || dialog.contains(active) || active.getClientRects().length === 0;
}

document.addEventListener('htmx:afterSwap', (event) => {
    if (!focusSection || event.detail?.target?.id !== 'content') return;
    focusSection = false;
    const heading = event.detail.target.querySelector('h1');
    if (!heading) return;
    if (!heading.hasAttribute('tabindex')) {
        heading.setAttribute('tabindex', '-1');
        heading.classList.add('outline-none');
    }
    heading.focus({ preventScroll: true });
});

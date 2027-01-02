/**
 * Alpine.js components for small UI state (docs/ui-conventions.md).
 * Templates use them by name, for example x-data="tabs('general')", and
 * x-bind="..." for the parts. base.html loads this file before Alpine.
 * Texts come from data-* attributes, so that templates translate them.
 */
// Copy a text to the clipboard, also on plain HTTP: the Clipboard API needs
// a secure context, so the fallback copies from a hidden textarea.
// callback(ok) tells if the copy worked. copyText and the page JS use it.
window.copyToClipboard = function (text, callback) {
    if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).then(() => {
            if (callback) callback(true);
        }).catch((err) => {
            console.warn('Clipboard API failed, trying fallback:', err);
            fallbackCopy(text, callback);
        });
    } else {
        fallbackCopy(text, callback);
    }
};

// The text of the prompt comes translated from base.html (data-copy-manual).
function manualCopyText() {
    return document.body.dataset.copyManual || 'Please copy this link manually:';
}

function fallbackCopy(text, callback) {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    textarea.style.left = '-9999px';
    // An open dialog makes the page behind it inert: a selection there copies
    // nothing. So the textarea goes into the dialog.
    const focused = document.activeElement;
    const parent = [...document.querySelectorAll('dialog[open]')].pop() ?? document.body;
    parent.appendChild(textarea);
    try {
        textarea.select();
        textarea.setSelectionRange(0, 99999); // For mobile devices
        const successful = document.execCommand('copy');
        if (callback) callback(successful);
        if (!successful) {
            console.warn('Fallback copy failed');
            alert(manualCopyText() + '\n\n' + text);
        }
    } catch (err) {
        console.error('All copy methods failed:', err);
        if (callback) callback(false);
        alert(manualCopyText() + '\n\n' + text);
    } finally {
        textarea.remove();
        focused?.focus({ preventScroll: true });
    }
}

document.addEventListener('alpine:init', function () {
    const Alpine = window.Alpine;

    // Show and hide a panel: x-data="disclosure" (or "disclosure(true)" for
    // open), x-bind="trigger" on the button, x-bind="panel" on the panel.
    Alpine.data('disclosure', function (open) {
        return {
            open: Boolean(open),
            panelId: '',
            init() {
                this.panelId = this.$id('disclosure');
            },
            toggle() {
                this.open = !this.open;
            },
            close() {
                this.open = false;
            },
            trigger: {
                ['@click']() {
                    this.toggle();
                },
                [':aria-expanded']() {
                    return String(this.open);
                },
                [':aria-controls']() {
                    return this.panelId;
                },
            },
            panel: {
                ['x-show']() {
                    return this.open;
                },
                [':id']() {
                    return this.panelId;
                },
            },
        };
    });

    // Tabs: x-data="tabs('first')", x-bind="tablist" on the list,
    // x-bind="tab('name')" on each tab button, x-bind="tabpanel('name')" on
    // each panel. With htmx tabs that load into one element, give its ID:
    // tabs('first', 'tab-body'). The arrow keys, Home and End move between tabs.
    Alpine.data('tabs', function (selected, sharedPanelId) {
        return {
            selected: selected || '',
            uid: '',
            init() {
                this.uid = this.$id('tabs');
            },
            panelId(name) {
                return sharedPanelId || this.uid + '-panel-' + name;
            },
            move(event, step) {
                const tabs = Array.from(event.currentTarget.querySelectorAll('[role="tab"]'));
                const index = tabs.indexOf(document.activeElement);
                let next;
                if (step === 'first') next = tabs[0];
                else if (step === 'last') next = tabs[tabs.length - 1];
                else next = tabs[(index + step + tabs.length) % tabs.length];
                next.focus();
                next.click();
            },
            tablist: {
                [':role']() {
                    return 'tablist';
                },
                ['@keydown.right.prevent'](event) {
                    this.move(event, document.dir === 'rtl' ? -1 : 1);
                },
                ['@keydown.left.prevent'](event) {
                    this.move(event, document.dir === 'rtl' ? 1 : -1);
                },
                ['@keydown.home.prevent'](event) {
                    this.move(event, 'first');
                },
                ['@keydown.end.prevent'](event) {
                    this.move(event, 'last');
                },
            },
            tab(name) {
                return {
                    [':role']: () => 'tab',
                    [':id']: () => this.uid + '-tab-' + name,
                    [':aria-selected']: () => String(this.selected === name),
                    [':aria-controls']: () => this.panelId(name),
                    [':tabindex']: () => (this.selected === name ? 0 : -1),
                    ['@click']: () => {
                        this.selected = name;
                    },
                };
            },
            tabpanel(name) {
                return {
                    [':role']: () => 'tabpanel',
                    [':id']: () => this.panelId(name),
                    [':aria-labelledby']: () => this.uid + '-tab-' + name,
                    [':tabindex']: () => 0,
                    ['x-show']: () => this.selected === name,
                };
            },
        };
    });

    // Copy a text: x-data="copyText" data-copy="the text" (or an element
    // with x-ref="source"), @click="copy()" on the button, and
    // data-copy-path="/a/path" copies a link: the path with the address of
    // the page, as the admin sees it.
    // x-show="copied" on the "Copied!" text (in a role="status" element).
    // A notice that the admin can close: x-data="dismissible" with
    // data-dismiss-key="<localStorage key>" and @click="dismiss()" on the
    // close button. The notice gets "hidden" and stays closed. Each notice
    // with the same key closes too, and the "dismissed" event (bubbles)
    // lets an itemCount list count again.
    Alpine.data('dismissible', function () {
        return {
            key: '',
            init() {
                this.key = this.$root.dataset.dismissKey;
                if (localStorage.getItem(this.key)) this.hide();
                window.addEventListener('wizarr:dismiss', (event) => {
                    if (event.detail === this.key) this.hide();
                });
            },
            dismiss() {
                localStorage.setItem(this.key, '1');
                window.dispatchEvent(new CustomEvent('wizarr:dismiss', { detail: this.key }));
            },
            hide() {
                this.$root.hidden = true;
                this.$root.dispatchEvent(new CustomEvent('dismissed', { bubbles: true }));
            },
        };
    });

    // A list that shows how many items it has: x-data="itemCount" on the
    // box, data-count-item on each item, x-text="count" on the number and
    // x-show="count > 0" on the box. An item with "hidden" does not count.
    Alpine.data('itemCount', function () {
        return {
            count: 0,
            init() {
                this.update();
                this.$root.addEventListener('dismissed', () => this.update());
            },
            update() {
                this.count = this.$root.querySelectorAll('[data-count-item]:not([hidden])').length;
            },
        };
    });

    Alpine.data('copyText', function () {
        return {
            copied: false,
            copy() {
                const source = this.$refs.source;
                const path = this.$el.closest('[data-copy-path]')?.dataset.copyPath;
                const text = (path ? window.location.origin + path : undefined)
                    ?? this.$el.closest('[data-copy]')?.dataset.copy
                    ?? (source ? (source.value ?? source.textContent) : '');
                window.copyToClipboard(text.trim(), (ok) => {
                    if (!ok) return;
                    this.copied = true;
                    setTimeout(() => {
                        this.copied = false;
                    }, 2000);
                });
            },
        };
    });

    // The form of a media server: x-data="serverForm" on the form. "type" is
    // the chosen server type (a select or radios named server_type), so the
    // form shows the fields and options of that type. The Servers dialog
    // (servers/_server_form.html) and the setup wizard (setup/server.html)
    // use it. After Back or a reload, the browser restores the chosen radio
    // after init(): a full page calls readType() again on pageshow.
    Alpine.data('serverForm', function () {
        return {
            type: '',
            init() {
                this.readType();
            },
            readType() {
                const field = this.$root.querySelector(
                    '[name="server_type"]:checked, select[name="server_type"]'
                );
                this.type = field ? field.value : '';
            },
        };
    });

    // The passkeys of the signed-in admin: x-data="passkeyManager". The
    // server refuses passkeys over plain HTTP, so "https" disables the
    // buttons. The profile and the setup wizard (setup/passkey.html) use it;
    // js/pages/profile.js runs the registration.
    Alpine.data('passkeyManager', function () {
        return {
            https: window.location.protocol === 'https:',
        };
    });

    // Ask before a plain form posts or a link opens: x-data="confirm" with
    // data-confirm="Delete this user?" (and data-confirm-label="Delete").
    // For htmx elements, use hx-confirm with data-confirm-dialog.
    Alpine.data('confirm', function () {
        return {
            init() {
                const element = this.$el;
                const ask = () => window.uiConfirm(element.dataset.confirm, element.dataset.confirmLabel);
                if (element.tagName === 'FORM') {
                    let confirmed = false;
                    element.addEventListener('submit', (event) => {
                        if (confirmed) return;
                        event.preventDefault();
                        ask().then((ok) => {
                            if (!ok) return;
                            confirmed = true;
                            element.requestSubmit(event.submitter);
                        });
                    });
                } else {
                    element.addEventListener('click', (event) => {
                        event.preventDefault();
                        ask().then((ok) => {
                            if (ok) window.location.assign(element.href);
                        });
                    });
                }
            },
        };
    });
});

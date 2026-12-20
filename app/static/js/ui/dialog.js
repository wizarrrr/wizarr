/**
 * Native <dialog> helpers for the modal macro (components/modal.html).
 *
 * - A button with data-dialog-open="<id>" opens the dialog with that ID.
 * - A button with data-dialog-close closes its dialog; the button value
 *   becomes dialog.returnValue.
 * - An htmx swap into a closed <dialog data-ui-dialog> opens it, so a
 *   button with hx-get and hx-target="#<id>-body" loads and opens a dialog.
 * - The response header "HX-Trigger: ui:close-dialog" closes the open dialogs.
 * - A click on the backdrop closes a dialog with data-light-dismiss.
 * - window.uiConfirm(message, confirmLabel) shows the confirm dialog of
 *   base.html and gives a Promise<boolean>. An element with hx-confirm and
 *   data-confirm-dialog uses it instead of the browser confirm().
 *
 * showModal() keeps the focus in the dialog, and Esc closes it.
 * The listeners are on the document, so they also work for htmx content.
 */
(function () {
    function open(dialog) {
        if (dialog && !dialog.open) dialog.showModal();
    }

    document.addEventListener('click', function (event) {
        const opener = event.target.closest('[data-dialog-open]');
        if (opener) {
            open(document.getElementById(opener.dataset.dialogOpen));
            return;
        }
        const closer = event.target.closest('[data-dialog-close]');
        if (closer) {
            closer.closest('dialog')?.close(closer.value || '');
            return;
        }
        // A click on the backdrop has the dialog element as its target.
        if (event.target.matches('dialog[data-ui-dialog][data-light-dismiss]')) {
            event.target.close();
        }
    });

    document.addEventListener('htmx:afterSwap', function (event) {
        // A history restore has no target.
        const target = event.detail && event.detail.target;
        if (target) open(target.closest('dialog[data-ui-dialog]'));
    });

    document.addEventListener('ui:close-dialog', function () {
        document.querySelectorAll('dialog[data-ui-dialog][open]').forEach(function (dialog) {
            dialog.close();
        });
    });

    window.uiConfirm = function (message, confirmLabel) {
        const dialog = document.getElementById('ui-confirm');
        if (!dialog) return Promise.resolve(window.confirm(message));

        const button = dialog.querySelector('[data-confirm-button]');
        button.dataset.defaultLabel = button.dataset.defaultLabel || button.textContent;
        button.textContent = confirmLabel || button.dataset.defaultLabel;
        dialog.querySelector('#ui-confirm-message').textContent = message;
        dialog.returnValue = '';
        open(dialog);
        return new Promise(function (resolve) {
            dialog.addEventListener('close', function () {
                resolve(dialog.returnValue === 'confirm');
            }, { once: true });
        });
    };

    document.addEventListener('htmx:confirm', function (event) {
        const element = event.detail.elt;
        if (!event.detail.question || !element.hasAttribute('data-confirm-dialog')) return;

        event.preventDefault();
        window.uiConfirm(event.detail.question, element.dataset.confirmLabel).then(function (ok) {
            // true: htmx does not ask with confirm() again.
            if (ok) event.detail.issueRequest(true);
        });
    });
})();

/**
 * Page module of the invite page with the account form (invite.html,
 * join_method "form"). Alpine shows the form ("disclosure" component); this
 * module moves the focus and shows that the form is on its way.
 */
const acceptButton = document.getElementById('accept-invite-btn');
const backButton = document.getElementById('back-btn');
const form = document.getElementById('join-form');

// Alpine shows the other screen in a microtask; the next frame has it.
acceptButton?.addEventListener('click', () => {
    requestAnimationFrame(() => {
        form?.querySelector('input:not([type="hidden"])')?.focus();
    });
});
backButton?.addEventListener('click', () => {
    requestAnimationFrame(() => acceptButton?.focus());
});

if (form) {
    const submitButton = document.getElementById('submit-btn');
    const label = submitButton.querySelector('span');
    const defaultLabel = label.textContent;

    // The browser checks the required fields first: an incomplete form does
    // not send this event, so the button stays enabled.
    form.addEventListener('submit', () => {
        submitButton.disabled = true;
        submitButton.setAttribute('aria-busy', 'true');
        label.textContent = form.dataset.loadingLabel;
    });

    // Back from the next page (back-forward cache): the form can be sent again.
    window.addEventListener('pageshow', () => {
        submitButton.disabled = false;
        submitButton.removeAttribute('aria-busy');
        label.textContent = defaultLabel;
    });
}

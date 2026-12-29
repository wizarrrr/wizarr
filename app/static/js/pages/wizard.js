/**
 * Page module of the wizard (wizard/frame.html, wizard/steps.html).
 *
 * htmx swaps only #wizard-content (the step with its step count). The
 * response headers give the new state: X-Wizard-Idx (step index),
 * X-Require-Interaction and X-Wizard-Step-Phase. This module then updates
 * the Previous / Next buttons (URLs, visibility, label). #wizard-wrapper
 * keeps the state in data-* attributes.
 * js/wizard-steps.js (attachInteractionGating) blocks Next on a step that
 * requires a click in the step.
 *
 * On a phone, a swipe to the left opens the next step and a swipe to the
 * right the previous one.
 */
const wrapper = document.getElementById('wizard-wrapper');

// data-step-url is the URL of a step with this number as its index.
const STEP_PLACEHOLDER = '987654321';
const SWIPE_THRESHOLD = 75;

function stepUrl(index) {
    return wrapper.dataset.stepUrl.replace(STEP_PLACEHOLDER, String(index));
}

function setNavAttributes(button, url, isNext) {
    button.setAttribute('href', url);
    button.setAttribute('hx-get', url);
    button.setAttribute('hx-target', '#wizard-content');
    button.setAttribute('hx-swap', 'outerHTML swap:0s');
    button.setAttribute('hx-indicator', '.htmx-indicator');
    button.setAttribute('hx-vals', isNext ? '{"dir":"next"}' : '{"dir":"prev"}');
}

function updateButtons(idx, maxIdx, requireInteraction) {
    const completionUrl = wrapper.dataset.completionUrl || '';
    const isFinal = idx === maxIdx && completionUrl !== '';

    ['wizard-prev-btn', 'wizard-prev-btn-desktop'].forEach((id) => {
        const button = document.getElementById(id);
        if (!button) return;
        setNavAttributes(button, stepUrl(idx - 1), false);
        button.hidden = idx === 0;
    });

    ['wizard-next-btn', 'wizard-next-btn-desktop'].forEach((id) => {
        const button = document.getElementById(id);
        if (!button) return;
        const label = button.querySelector('[data-label]');

        if (isFinal) {
            setNavAttributes(button, completionUrl, true);
            button.removeAttribute('hx-vals');
            button.dataset.finalStep = '1';
            button.hidden = false;
            if (label) label.textContent = button.dataset.finalLabel;
        } else {
            setNavAttributes(button, stepUrl(idx + 1), true);
            delete button.dataset.finalStep;
            button.hidden = idx === maxIdx;
            if (label) label.textContent = button.dataset.defaultLabel;
        }

        // The button stays on the page from step to step: remove the gating
        // of the last step, so that wizard-steps.js attaches it again for a
        // step that requires interaction.
        if (button._clickBlocker) button.removeEventListener('click', button._clickBlocker, true);
        if (button._keyBlocker) button.removeEventListener('keydown', button._keyBlocker, true);
        delete button._clickBlocker;
        delete button._keyBlocker;
        delete button.dataset.interactionGatingAttached;
        delete button.dataset.savedHxGet;
        button.removeAttribute('tabindex');
        button.style.opacity = '';
        button.style.cursor = '';

        if (requireInteraction) {
            button.setAttribute('aria-disabled', 'true');
            button.dataset.disabled = '1';
        } else {
            button.removeAttribute('aria-disabled');
            delete button.dataset.disabled;
        }
    });

    window.htmx.process(wrapper);
    if (typeof window.attachInteractionGating === 'function') {
        window.attachInteractionGating(wrapper);
    }
}

function updateFrame(xhr) {
    // htmx follows an HX-Redirect (the done page) by itself.
    if (!xhr || xhr.getResponseHeader('HX-Redirect')) return;

    const idx = parseInt(xhr.getResponseHeader('X-Wizard-Idx'), 10);
    const maxIdx = parseInt(wrapper.dataset.maxIdx, 10);
    if (Number.isNaN(idx) || Number.isNaN(maxIdx) || idx < 0 || idx > maxIdx) {
        console.error('Wizard: step index out of range', { idx, maxIdx });
        return;
    }

    wrapper.dataset.currentIdx = String(idx);
    const stepPhase = xhr.getResponseHeader('X-Wizard-Step-Phase');
    if (typeof stepPhase === 'string') {
        wrapper.dataset.stepPhase = stepPhase;
    }

    updateButtons(idx, maxIdx, xhr.getResponseHeader('X-Require-Interaction') === 'true');
}

function addSwipe() {
    let startX = 0;
    let startY = 0;

    wrapper.addEventListener('touchstart', (event) => {
        startX = event.touches[0].clientX;
        startY = event.touches[0].clientY;
    }, { passive: true });

    wrapper.addEventListener('touchend', (event) => {
        // A swipe on a slideshow goes to its next picture (slideshow.js).
        if (event.target.closest('[data-slideshow]')) return;
        const touch = event.changedTouches[0];
        const dx = startX - touch.clientX;
        // A vertical scroll is not a swipe.
        if (Math.abs(dx) < SWIPE_THRESHOLD || Math.abs(dx) < Math.abs(startY - touch.clientY)) return;

        // In a right-to-left language, the next step is to the right.
        const forward = document.dir === 'rtl' ? dx < 0 : dx > 0;
        const button = document.getElementById(forward ? 'wizard-next-btn' : 'wizard-prev-btn');
        if (button && !button.hidden && !button.hasAttribute('aria-disabled')) {
            button.click();
        }
    }, { passive: true });
}

if (wrapper) {
    document.body.addEventListener('htmx:afterSwap', (event) => {
        if (event.detail?.target?.id === 'wizard-content') {
            updateFrame(event.detail.xhr);
        }
    });
    addSwipe();
}

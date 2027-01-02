/* wizard-steps.js: the Next-button gating of the public wizard. A step
   that needs an interaction (data-disabled="1" on the Next buttons) keeps
   Next blocked until the user clicks a link or a button in the step
   content. A step without a link and without a button has nothing to click,
   so its Next stays open. The buttons of a slideshow only change the
   picture, so they do not count. The wizard editor has its own page JS
   (js/pages/wizard-admin.js). */

const NOT_A_SLIDE_BUTTON = ':not([data-slide-step])';

// Attach Next-button gating that requires an interaction inside step content
function attachInteractionGating(root = document) {
  // Handle both mobile and desktop next buttons (updated after button refactoring)
  const mobileNext = root.querySelector('#wizard-next-btn');
  const desktopNext = root.querySelector('#wizard-next-btn-desktop');

  // Get all next buttons that exist
  const nextButtons = [mobileNext, desktopNext].filter(btn => btn !== null);

  if (nextButtons.length === 0) return;

  // Check if any button requires interaction (they should all have same state)
  const requiresInteraction = nextButtons.some(btn => btn.dataset.disabled === '1');
  if (!requiresInteraction) return;

  const stepContent = root.querySelector('#wizard-wrapper .prose') || root.querySelector('#wizard-content .prose');
  if (!stepContent || !stepContent.querySelector(`a[href], button${NOT_A_SLIDE_BUTTON}`)) {
    enableAllButtons();
    return;
  }

  // Process each button
  nextButtons.forEach(next => {
    if (next.dataset.interactionGatingAttached === '1') return;
    next.dataset.interactionGatingAttached = '1';

    const content = root.querySelector('#wizard-wrapper .prose') || root.querySelector('#wizard-content .prose');

    // 1) Hard-disable HTMX by removing hx-get temporarily
    const savedHxGet = next.getAttribute('hx-get');
    if (savedHxGet != null) {
      next.dataset.savedHxGet = savedHxGet;
      next.removeAttribute('hx-get');
    }

    // 2) Block clicks & keyboard activation at capture phase (before htmx)
    function clickBlocker(e) {
      if (next.dataset.disabled === '1') {
        e.preventDefault();
        e.stopPropagation();
      }
    }
    function keyBlocker(e) {
      if (next.dataset.disabled === '1' && (e.key === 'Enter' || e.key === ' ')) {
        e.preventDefault();
        e.stopPropagation();
      }
    }
    next.addEventListener('click', clickBlocker, true);  // capture
    next.addEventListener('keydown', keyBlocker, true);  // capture

    // 3) Apply disabled affordance & interaction lock
    next.setAttribute('tabindex', '-1');
    next.style.opacity = '0.6';
    next.style.cursor = 'not-allowed';

    // Store button-specific handlers for cleanup
    next._clickBlocker = clickBlocker;
    next._keyBlocker = keyBlocker;
  });

  // Shared enable function that enables ALL next buttons at once
  function enableAllButtons() {
    nextButtons.forEach(next => {
      // Restore HTMX capability first
      const restoredHxGet = next.dataset.savedHxGet != null;
      if (restoredHxGet) {
        next.setAttribute('hx-get', next.dataset.savedHxGet);
        delete next.dataset.savedHxGet;
      }

      next.dataset.disabled = '0';
      next.removeAttribute('aria-disabled');
      next.removeAttribute('title'); // "Click the link in this step ..."
      next.removeAttribute('tabindex');
      next.style.pointerEvents = '';
      next.style.opacity = '';
      next.style.cursor = '';

      // Remove blockers using stored references
      if (next._clickBlocker) {
        next.removeEventListener('click', next._clickBlocker, true);
        delete next._clickBlocker;
      }
      if (next._keyBlocker) {
        next.removeEventListener('keydown', next._keyBlocker, true);
        delete next._keyBlocker;
      }

      // htmx loads with "defer". On a full page load, htmx processes the
      // button after the gating removed hx-get, so htmx did not bind it.
      // Process the button again, so that htmx reads the restored hx-get.
      if (restoredHxGet && window.htmx) {
        htmx.process(next);
      }
    });

    // Remove content listener
    const content = root.querySelector('#wizard-wrapper .prose') || root.querySelector('#wizard-content .prose');
    if (content && content._interactionHandler) {
      content.removeEventListener('click', content._interactionHandler, true);
      delete content._interactionHandler;
    }
  }

  // Single interaction handler for the content area
  function handler(ev) {
    const t = ev.target;
    if (!t) return;
    if (t.closest && t.closest(`a, button${NOT_A_SLIDE_BUTTON}`) !== null) enableAllButtons();
  }

  // Listen for any click within the content that bubbles/captures from links/buttons
  const content = root.querySelector('#wizard-wrapper .prose') || root.querySelector('#wizard-content .prose');
  if (content) {
    content.addEventListener('click', handler, true);
    content._interactionHandler = handler; // Store for cleanup
  }
}

document.addEventListener('DOMContentLoaded', () => {
  attachInteractionGating();
});
document.body.addEventListener('htmx:load', e => {
  attachInteractionGating(e.target);
});

// In-App Browser Escape
// Detects when Wizarr is opened in an in-app browser (e.g., Instagram, Facebook, etc.)
// and provides a way to open the link in the user's default browser

(function() {
  'use strict';

  // Guard against double execution
  if (window.wizarrInAppEscapeLoaded) {
    return;
  }
  window.wizarrInAppEscapeLoaded = true;

  // Import dependencies from node_modules
  const InAppSpy = window.InAppSpy;

  if (!InAppSpy) {
    console.warn('In-app escape dependencies not loaded');
    return;
  }

  // Initialize InAppSpy
  const { isInApp, appKey } = InAppSpy();

  // Only proceed if we're in an in-app browser
  if (!isInApp) {
    return;
  }

  // Get the OS name: "ios", "android" or "" (other platforms).
  // This small check replaces the Bowser library (125 KB).
  const os = detectOS(window.navigator.userAgent);

  console.log('In-app browser detected on:', os, 'App:', appKey);

  // Get the current URL
  const currentUrl = window.location.href;

  // Handle Android
  if (os === 'android') {
    // Parse the URL to construct the intent link
    const url = new URL(currentUrl);
    const scheme = url.protocol.replace(':', ''); // 'http' or 'https'
    const host = url.host;
    const path = url.pathname + url.search + url.hash;

    // Create intent link for Android: intent://example.com/path#Intent;scheme=https;end
    const intentLink = `intent://${host}${path}#Intent;scheme=${scheme};end`;

    // Attempt to auto-redirect
    try {
      window.location.replace(intentLink);
    } catch (error) {
      console.warn('Auto-redirect failed, showing manual option:', error);
    }

    // Create a banner with a manual link as fallback
    createEscapeBanner(intentLink, 'android');
  }
  // Handle iOS
  else if (os === 'ios') {
    let escapeLink;

    // Parse URL for web search link
    const url = new URL(currentUrl);

    // Special handling for Snapchat - use web search
    if (appKey === 'snapchat') {
      escapeLink = `x-web-search://?${url.host}`;
      console.log('Using web search escape for Snapchat:', escapeLink);
    } else {
      // For all other in-app browsers, use Safari escape scheme
      escapeLink = currentUrl.replace(/^https?:\/\//, 'x-safari-https://');
      console.log('Using Safari escape:', escapeLink);
    }

    // Attempt to open with the escape link
    try {
      window.location.replace(escapeLink);
    } catch (error) {
      console.warn('Escape attempt failed, showing manual instructions:', error);
    }

    // Show banner with instructions as fallback
    createEscapeBanner(escapeLink, 'ios');
  }
  // Other platforms
  else {
    console.log('In-app browser detected but platform not supported:', os);
  }

  /**
   * Returns "ios", "android" or "" from the user agent string
   */
  function detectOS(userAgent) {
    if (/iPhone|iPad|iPod/i.test(userAgent)) {
      return 'ios';
    }
    if (/Android/i.test(userAgent)) {
      return 'android';
    }
    // iPadOS 13+ sends a desktop Mac user agent. A touch screen identifies it.
    if (/Macintosh/i.test(userAgent) && navigator.maxTouchPoints > 1) {
      return 'ios';
    }
    return '';
  }

  /**
   * Shows a dismissible banner that tells the user to open the page in the
   * default browser. The markup and its translated texts come from the
   * <template id="inapp-escape-banner"> of the page (public/_inapp_escape.html).
   */
  function createEscapeBanner(link, platform) {
    // Check if banner already exists
    if (document.getElementById('wizarr-inapp-banner')) {
      return;
    }

    const template = document.getElementById('inapp-escape-banner');
    if (!template) {
      return;
    }
    const banner = template.content.firstElementChild.cloneNode(true);

    // Keep the instructions for this platform only
    banner.querySelectorAll('[data-platform]').forEach(function(element) {
      if (element.dataset.platform !== platform) {
        element.remove();
      }
    });
    const openLink = banner.querySelector('[data-inapp-link]');
    if (openLink) {
      openLink.href = link;
    }
    banner.querySelector('[data-inapp-close]').addEventListener('click', function() {
      banner.remove();
      document.body.style.paddingTop = '';
    });

    // Insert banner at the top of the body
    document.body.insertBefore(banner, document.body.firstChild);

    // Add padding to body to prevent content from being hidden
    document.body.style.paddingTop = `${banner.offsetHeight}px`;
  }
})();

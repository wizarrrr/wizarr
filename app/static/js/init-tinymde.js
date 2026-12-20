function attachTinyMDE() {
  const modal = document.getElementById('step-modal') || document;
  const textarea = modal.querySelector('textarea[name="markdown"]');
  if (!textarea || textarea.dataset.tinymdeAttached) return;
  textarea.dataset.tinymdeAttached = '1';
  if (typeof TinyMDE === 'undefined') {
    console.warn('TinyMDE not loaded');
    return;
  }

  // Create TinyMDE editor and store reference for widget insertion
  const editor = new TinyMDE.Editor({ textarea: textarea });
  textarea.tinyMDEEditor = editor; // Store reference on textarea

  // markdown_field (settings/wizard/_macros.html) styles the editor with
  // the field tokens.
  const edRoot = textarea.nextElementSibling; // TinyMDE inserts after textarea
  if (edRoot) {
    edRoot._tinyMDEInstance = editor; // Also store on DOM element
  }
}

document.addEventListener('htmx:afterOnLoad', attachTinyMDE);
document.addEventListener('DOMContentLoaded', attachTinyMDE); 
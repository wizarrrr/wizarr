/**
 * Page module of the components demo page (admin/components_demo.html).
 * It shows the rules of docs/ui-conventions.md: no inline script, texts
 * from data-* attributes, and one listener on the document.
 */
document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-demo-confirm]');
    if (!button) return;

    window.uiConfirm(button.dataset.demoConfirm).then((ok) => {
        const result = button.parentElement.querySelector('[data-demo-result]');
        result.textContent = ok ? button.dataset.demoYes : button.dataset.demoNo;
    });
});

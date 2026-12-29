/**
 * Page module of the wizard step editor (Settings > Wizard,
 * templates/settings/wizard/ and templates/modals/wizard-*.html).
 *
 * The shell loads this module one time for each full page load. The editor
 * comes later with htmx, so the code uses htmx.onLoad() and listeners on the
 * document, and it is idempotent.
 *
 * - Drag and drop of the step lists (SortableJS) and the reorder requests.
 * - The "Add..." buttons of the step editor put a widget or a card into the
 *   Markdown editor (tiny-mde, js/init-tinymde.js).
 * - The preset form shows the fields of the selected preset.
 * - The import form asks before "Replace Existing" replaces the steps.
 */

// ─── Drag and drop ──────────────────────────────────────────────────────
// A list: <ol data-sortable="steps|bundle" data-reorder-url data-refresh-url>
// with an <li data-id> for each step and a .drag handle in each step.

function stepItems(list) {
    return Array.from(list.querySelectorAll(':scope > li[data-id]'));
}

function saveOrder(list, body) {
    fetch(list.dataset.reorderUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    })
        .then((response) => {
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
        })
        .catch(() => {
            // Show the order of the server again. The list shows the error
            // that the server flashed (for example a conflict).
            window.htmx.ajax('GET', list.dataset.refreshUrl, { target: '#tab-body', swap: 'innerHTML' });
        });
}

// The default steps of a server type: the list gets the step in its category.
function saveSteps(list) {
    saveOrder(list, {
        server_type: list.dataset.server,
        category: list.dataset.category,
        order: stepItems(list).map((item) => Number(item.dataset.id)),
    });
}

// A bundle: one order for all the columns of the bundle. A step that moved to
// another column sends its new category; the others send null.
function saveBundle(list) {
    const columns = Array.from(
        document.querySelectorAll('ol[data-sortable="bundle"]'),
    )
        .filter((column) => column.dataset.bundle === list.dataset.bundle)
        .sort((a, b) => Number(a.dataset.bundleColumn) - Number(b.dataset.bundleColumn));

    const order = [];
    columns.forEach((column) => {
        const columnCategory = column.dataset.category;
        stepItems(column).forEach((item) => {
            const category = columnCategory && columnCategory !== 'other'
                ? columnCategory
                : item.dataset.category || null;
            const original = item.dataset.originalCategory || null;
            order.push({
                id: Number(item.dataset.id),
                category: !category || category === original ? null : category,
            });
            item.dataset.category = category || '';
            item.dataset.originalCategory = item.dataset.category;
        });
    });
    saveOrder(list, { order });
}

function attachSortable(list) {
    if (list.dataset.sortableAttached || typeof window.Sortable === 'undefined') return;
    list.dataset.sortableAttached = '1';

    const isBundle = list.dataset.sortable === 'bundle';
    // A step moves only between the lists of one server type or one bundle.
    const group = isBundle ? `bundle-${list.dataset.bundle}` : `steps-${list.dataset.server}`;

    new window.Sortable(list, {
        group,
        animation: 150,
        handle: '.drag',
        draggable: 'li[data-id]',
        // One class name each (Sortable.js fails on a name with a space).
        // The lists style them (settings/wizard/_macros.html).
        ghostClass: 'step-ghost',
        chosenClass: 'step-chosen',
        dragClass: 'step-drag',
        fallbackOnBody: true,
        onEnd(event) {
            if (event.from === event.to && event.oldIndex === event.newIndex) return;
            if (isBundle) saveBundle(event.to);
            else saveSteps(event.to);
        },
    });
}

if (window.htmx) {
    window.htmx.onLoad((root) => {
        if (root.matches('ol[data-sortable]')) attachSortable(root);
        root.querySelectorAll('ol[data-sortable]').forEach(attachSortable);
    });
}

// ─── Markdown editor ────────────────────────────────────────────────────

// Widget and card syntax for the "Add..." buttons (data-insert-snippet).
const SNIPPETS = {
    recently_added_media: '{{ widget:recently_added_media libraries="" limit=6 }}',
    collection_media: '{{ widget:collection_media collection="Collection Name" limit=15 }}',
    button: '{{ widget:button url="https://example.com" text="Click Here" }}',
    card: '|||\n# Card Title\n\nYour card content here. Supports **markdown** formatting.\n\n'
        + '* Bullet points\n* Work too\n\n|||',
    image: '{{ widget:image url="https://example.com/picture.jpg" caption="What the picture shows" }}',
    slideshow: '{{ widget:slideshow\n'
        + '  url="https://example.com/picture-1.jpg" caption="First picture"\n'
        + '  url="https://example.com/picture-2.jpg" caption="Second picture"\n}}',
    get_the_app: '{{ widget:get_the_app }}',
};

document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-insert-snippet]');
    const snippet = button && SNIPPETS[button.dataset.insertSnippet];
    const textarea = button?.closest('form')?.querySelector('textarea[name="markdown"]');
    if (!snippet || !textarea) return;

    const text = `\n\n${snippet}\n\n`;
    if (textarea.tinyMDEEditor) {
        textarea.tinyMDEEditor.paste(text);
    } else {
        textarea.setRangeText(text, textarea.selectionStart, textarea.selectionEnd, 'end');
        textarea.focus();
    }
});

// js/init-tinymde.js makes the editor after the htmx swap. Give the editor
// (a contenteditable element) a role and the label of the field.
document.addEventListener('htmx:afterOnLoad', () => {
    document.querySelectorAll('[data-markdown-field] .TinyMDE:not([role])').forEach((editor) => {
        editor.setAttribute('role', 'textbox');
        editor.setAttribute('aria-multiline', 'true');
        editor.setAttribute('aria-labelledby', editor.closest('[data-markdown-field]').dataset.labelId);
    });
});

// ─── Preset and import forms ────────────────────────────────────────────

// Show the fields and the description of the selected preset only.
document.addEventListener('change', (event) => {
    const select = event.target.closest('[data-preset-select]');
    if (!select) return;
    select.form.querySelectorAll('[data-preset-fields]').forEach((element) => {
        element.hidden = element.dataset.presetFields !== select.value;
    });
});

// "Replace Existing" deletes the current steps and bundles: ask first. This
// listener runs before htmx (capture phase), so it works for both forms.
document.addEventListener('submit', (event) => {
    const form = event.target.closest('form[data-replace-confirm]');
    if (!form || !form.elements.namedItem('replace_existing')?.checked) return;
    if (form.dataset.replaceConfirmed) {
        delete form.dataset.replaceConfirmed;
        return;
    }
    event.preventDefault();
    event.stopPropagation();
    window.uiConfirm(form.dataset.replaceConfirm, form.dataset.replaceLabel).then((ok) => {
        if (!ok) return;
        form.dataset.replaceConfirmed = '1';
        form.requestSubmit(event.submitter);
    });
}, true);

# UI conventions

These rules apply to every template that the redesign ("Cinema") touches.
The stack stays Jinja + htmx + Alpine.js + Tailwind CSS 4. There is no
single-page app.

To see every component in the light and the dark theme, sign in as an admin
and open `/admin/_components` (not in the navigation).

## Where things are

| What | Where |
|---|---|
| Tokens, component classes, the font | `app/static/src/style.css` |
| Jinja macros | `app/templates/components/<family>.html` |
| Alpine components, dialog helper | `app/static/js/ui/components.js`, `app/static/js/ui/dialog.js` |
| JS of one page | `app/static/js/pages/<page>.js` |
| Demo page | `app/templates/admin/components_demo.html` |

## Tokens

Use these classes. They change with dark mode by themselves.

- Surfaces: `bg-canvas` (page), `bg-surface` (cards), `bg-surface-2`,
  `bg-surface-3`, `bg-surface-4` (rows, chips, hover).
- Text: `text-fg`, `text-fg-muted`, `text-fg-subtle`.
- Accent (the Wizarr red): `bg-accent` (dots and bars only),
  `bg-accent-fill` / `hover:bg-accent-fill-hover` (filled buttons),
  `text-accent-text` (red text), `bg-accent-soft`, `text-on-accent`.
- Status: `text-success`, `text-warning`, `text-danger`, with
  `bg-success-soft`, `bg-warning-soft`, `bg-danger-soft`, and the dots
  `bg-success-dot`, `bg-warning-dot`, `bg-danger`; `bg-danger-fill`.
- Lines: `border-line` (separators), `border-field-line` (inputs, 3:1),
  `outline-ring` (focus).
- Server colours: `bg-plex`, `bg-jellyfin`, `bg-emby`, `bg-abs` (logo
  tiles, at `/15` for a tint). Not for text.
- Type: `text-meta` (14 px), `text-body` (16), `text-heading` (18),
  `text-subtitle` (22), `text-title` (28), `text-display` (40).
- Radius: `rounded-control`, `rounded-card`, `rounded-sheet`.
  Shadow: `shadow-card`, `shadow-overlay`, `shadow-bar`.
- Font: `font-sans` (all text), `font-display` (headings; `h1` to `h6` use
  it by default). Use `tabular-nums` for times and counts that must line up
  (tables have it).
- Animations: `animate-rise` (an element appears; it plays again each time
  `x-show` shows the element), `animate-drift` (the slow move of the
  poster wall), and `animate-tunnel` and `animate-tunnel-fast` (the dashed
  lines of the drawing on `/setup/cloud`). Always write them with
  `motion-safe:`, for example
  `motion-safe:animate-rise`, so that the "reduce motion" setting stops
  them.

Every text colour has a contrast of 4.5:1 or more on the surfaces above.

### Do not

- Do not add `dark:` pairs for surfaces, text or borders. Use the tokens.
- Do not use `accent` or `primary` for text. Use `text-accent-text`.
- Do not use the old names (`primary`, `primary_hover`, `secondary`,
  `gray-*` colours) in new markup. They stay until the end of the redesign.
- Do not add a UI library (Flowbite, a component kit) or an animation
  library. Use the component macros, the Alpine components and the
  `rise` and `drift` animations.
- Style a form control with the `field`, `checkbox` or `switch` class (the
  `form.html` macros add them). Tailwind's base styles reset a control
  without one of these classes: it has no border and no padding.
- Do not set `color-scheme` yet.
- Do not build class names from strings (`'bg-' + colour`), in Jinja or in
  JS. Tailwind finds only complete class names in the source.
- No new `onclick=`, no `classList` colour toggles, no inline style for
  colours.

### Font

Apple devices use their system font (SF Pro): `-apple-system` (Safari) and
`BlinkMacSystemFont` (Chrome) come first in `--font-sans`. The other
devices use Inter 4 (SIL Open Font License 1.1), self-hosted from
`@fontsource-variable/inter` (variable: optical size and weight 100 to 900,
normal and italic). Hebrew, Arabic, Chinese and emoji use the system fonts.

- An Apple device loads no font file. Do not preload Inter (or another
  font) in `base.html`: a preload makes every device load the file.
  `tests/test_static_assets.py` checks the font order and that no page
  preloads a font.
- Each `@font-face` of Inter has a `unicode-range`: on the other devices, a
  Latin page loads only the Latin file (72.9 KB). The Latin-ext, Cyrillic,
  Greek, Vietnamese and italic files load only for such text.
- The build (`copy-assets.js`) copies each font file that `main.css` loads,
  and the licence, to `app/static/css/files/`, and adds a content hash to
  the URLs. Do not commit these files.

To change the font, edit the "UI font" part of `style.css`: the `@import`
of the Fontsource CSS, and `--font-sans` (all text) and `--font-display`
(headings). Then change `LATIN_FONT` in `tests/test_static_assets.py`.
Note: the per-subset CSS files of the static Fontsource packages have no
`unicode-range`; write those `@font-face` rules in `style.css`.

## Component macros

Import the macros that a template uses. Texts come translated from the
caller. Every macro has `attrs={...}` for other attributes (`hx-*`,
`data-*`, `x-*`) and most have `class="..."`.

```jinja
{% from "components/button.html" import button, link_button, icon_button %}
```

| Macro | Example |
|---|---|
| `button(label, variant="primary", type="button", icon=None, disabled=False, icon_end=None)` | `{{ button(_("Save"), type="submit") }}` |
| `link_button(label, href, variant="secondary", icon=None, icon_end=None)` | `{{ link_button(_("Open Plex"), url, icon="external") }}` |
| `icon_button(label, icon, variant="ghost")` | `{{ icon_button(_("Delete"), "trash", "danger") }}` |
| `icon(name, class="size-5")` | `{{ icon("plus") }}` |
| `form(action, method="post")` + caller | `{% call form(url_for("auth.login")) %}...{% endcall %}` |
| `field(name, label, type="text", value=None, help=None, error=None, autocomplete=None, required=False)` | `{{ field("email", _("Email"), type="email", autocomplete="email", error=errors.email) }}` |
| `select(name, label, options, selected=None)` | `{{ select("server", _("Server"), [(s.id, s.name) for s in servers]) }}` |
| `checkbox(name, label, checked=False, help=None)` | `{{ checkbox("downloads", _("Allow downloads")) }}` |
| `toggle(name, label, checked=False, help=None)` | `{{ toggle("live_tv", _("Live TV"), checked=True) }}` |
| `card(title=None, subtitle=None, level=2)` + caller | `{% call card(_("Server health")) %}...{% endcall %}` |
| `badge(label, tone="neutral", dot=True)` | `{{ badge(_("Online"), "success") }}` |
| `invite_status(status)` | `{{ invite_status(invite.status) }}` |
| `table(columns, caption=None)`, `row()`, `cell(label, value=None)`, `empty_row(colspan, title, text=None)` | see `components/table.html` |
| `page_header(title, subtitle=None, id=None)` + caller for actions | `{% call page_header(_("Invitations")) %}{{ button(...) }}{% endcall %}` |
| `empty_state(title, text=None, icon="inbox")` + caller for actions | `{{ empty_state(_("No users yet")) }}` |
| `alert(message=None, tone="info", title=None, dismissible=False)` | `{{ alert(_("The server does not answer."), "danger") }}` |
| `modal(id, title, description=None, size="md", light_dismiss=False)` + caller, `modal_actions()` | see below |

`icon` puts the icon before the label, `icon_end` after it (for example
`icon_end="arrow-right"` on "Next"). The `arrow-left` and `arrow-right`
icons point the other way in right-to-left languages.

Field types: `text`, `email`, `password` (with the show/hide button),
`number`, `url`, `search`, `textarea`. The field gets `id="field-<name>"`
unless you give `id=`. Help and error texts are linked with
`aria-describedby`, and an error sets `aria-invalid="true"`.

Badge tones: `neutral`, `success`, `warning`, `danger`, `accent`.
Invitation states: active (success), used (neutral), expired (danger),
unlimited (accent).

Tables are tables from 768 px. On phones, each row is a card, and each cell
shows its column name: give each `cell()` its column label.

### Dialogs

```jinja
{{ button(_("Edit"), "secondary", attrs={"data-dialog-open": "edit-user"}) }}
{% call modal("edit-user", _("Edit user")) %}
  {% call form(url_for("admin.user_detail", db_id=user.id)) %}
    {{ field("email", _("Email"), type="email", value=user.email) }}
    {% call modal_actions() %}{{ button(_("Save"), type="submit") }}{% endcall %}
  {% endcall %}
{% endcall %}
```

- `data-dialog-open="<id>"` opens the dialog. Esc, the close button and any
  button with `data-dialog-close` close it (its `value` becomes
  `returnValue`); the native `<dialog>` keeps the focus inside. Do not use
  `<form method="dialog">`: some tests expect pages without a form.
- htmx: load content with `hx-get` and `hx-target="#<id>-body"`. The swap
  opens the dialog. To close it from the server, send the response header
  `HX-Trigger: ui:close-dialog`. For a request from inside the dialog with
  `hx-swap="none"`, use `HX-Trigger-After-Settle`: htmx sends its swap event
  also for an empty swap, and that opens the dialog again.
- To show an error in a dialog, send it with `HX-Retarget: #<id>-body` and
  `HX-Reswap: innerHTML`. `tests/test_response_targets.py` fails for a
  target that no template has.
- A side sheet (a dialog at the end side, full height; full screen on
  phones): add the class `ui-sheet` to a `ui-dialog`. Example: the
  create-invite sheet in `modals/invite_sheet.html`.
- To ask before an action: `window.uiConfirm(message, label)` gives a
  `Promise<boolean>`. On an htmx element, add `data-confirm-dialog` to
  `hx-confirm="..."` to use the same dialog (and `data-confirm-label`).

### What's new

After an upgrade, the admin shell shows the latest edition of "What's new"
one time to each admin account (`app/services/whats_new.py`). The column
`admin_account.whats_new_seen` keeps the last edition that the admin
closed. A new account starts at the latest edition, so a new install does
not show it. The "What's new" link of the account menu opens it again.

To add an edition for a release:

1. Add an `Edition` at the end of `EDITIONS`, with a new `id`. Write short
   sentences in `_l()`.
2. Give each card a `visual`: an illustration of
   `templates/whats_new/_visuals.html` (tokens only, no text). Add one there
   for a new page.
3. "Show me" loads the card `url` into its `target`: `#content` with a
   `hash` for an admin section, or the body of a dialog. For a sub-page of
   Settings, use `/settings?tab=<name>` (`LINKED_TABS` in
   `app/blueprints/settings/routes.py`).
4. For a page of another site, set `external=True` and the text of the button
   (`action`). The `url` must start with `https://`. The link opens a new tab
   without the referrer, and the dialog stays open.

A new edition needs no migration. `js/pages/whats-new.js` loads only in
`admin.html` (the dialog is not in the full `/settings/` page).

## Alpine.js

Alpine is the only tool for small UI state (open/close, tabs, toggles,
copy). Use the named components; do not write objects in `x-data`.

| Component | Use |
|---|---|
| `disclosure` / `disclosure(true)` | `x-bind="trigger"` on the button, `x-bind="panel"` (and `x-cloak`) on the panel |
| `tabs('first')` / `tabs('first', 'tab-body')` | `x-bind="tablist"`, `x-bind="tab('name')"`, `x-bind="tabpanel('name')"`; the second argument is for htmx tabs that load into one element |
| `copyText` | `data-copy="text"` (or `x-ref="source"`), `@click="copy()"`, `x-show="copied"` in a `role="status"` element |
| `confirm` | on a plain form or link: `x-data="confirm" data-confirm="..." data-confirm-label="..."` |
| `dismissible` | a notice that stays closed: `data-dismiss-key="<localStorage key>"`, `@click="dismiss()"` on the close button |
| `itemCount` | a list that counts its shown items: `data-count-item` on each item, `x-text="count"`, `x-show="count > 0"` |
| `serverForm` | the form of a media server: `type` is the chosen `server_type` (a select or radios), for `x-show` of the fields of that type |
| `passkeyManager` | the passkeys of the admin: `https` is false on plain HTTP, for `:disabled` and the HTTPS notice |

Add a new component to `js/ui/components.js` when two pages need it. Give
texts to components with `data-*` attributes, so that the template
translates them. Put `x-cloak` on elements that start hidden.

## Page JS

- Page JS goes in `app/static/js/pages/<page>.js`, loaded by the page
  (`<script type="module" src="...">` in `{% block layout_scripts %}`, with
  `{{ super() }}`). See `js/pages/components-demo.js`.
- Admin sections are fragments in `#content`. Alpine starts before module
  scripts run, so a fragment must not load its own module: add the module
  name to `admin/_page_scripts.html`. The shell and the full `/settings/`
  page load these modules one time, before htmx loads a section. Register
  an Alpine component with `window.Alpine.data(...)` when `window.Alpine`
  exists, else in an `alpine:init` listener (see `js/pages/home.js`).
- A template keeps 20 lines of inline script or fewer. Give data with
  `data-*` attributes or a `<script type="application/json">` tag.
- A module runs one time for each full page load. For content that htmx
  adds later, use listeners on `document` or `htmx.onLoad()`.
- `app/static/js/` is not a Tailwind source, except `js/ui/` and
  `js/pages/`. Prefer `aria-*` and `data-*` states with CSS to class changes.
- Python files are not Tailwind sources, except the HTML strings of
  `app/services/wizard_widgets.py` and `wizard_presets.py`. Add an
  `@source` line in `style.css` before you put classes in other Python code.

## htmx

- Keep every ID, `hx-*` URL and target that tests and JS use. The list:

| Where | IDs / hooks | Used by |
|---|---|---|
| Invite page | `#page-header` (with the `<h1>` text "You've been invited!"), `#welcome-screen`, `#form-screen`, `#accept-invite-btn`, `#submit-btn`, `#back-btn`, `#card-container`, `#plex-oauth-error`, field names `username`, `email`, `password`, `confirm_password`, `code` | `tests/e2e/test_invitation_e2e.py`, inline JS, `plex-oauth.js` |
| Password step | field names `password`, `confirm`, `generate`; POST to `/j/<code>/password` | `tests/test_invite_password_step.py` |
| Wizard | `#wizard-content`, `#wizard-next-btn-desktop`, `data-final-step`, the step `hx-get` URLs, `.htmx-indicator` | `tests/e2e/test_wizard_require_interaction_e2e.py`, `wizard-steps.js` |
| Guide blocks | `[data-get-the-app]`, `[data-this-device]`, `[data-device-name]`, `[data-browser-link]`, `[data-app-link]`, `[data-device-groups]`, `[data-device-group]`, `li[data-device]`, `[data-label]`; `[data-slideshow]`, `[data-slides]`, `[data-slide-controls]`, `[data-slide-step]`, `[data-slide-position]`; `[data-admin-note]` | `js/pages/get-the-app.js`, `js/pages/slideshow.js`, `js/pages/wizard.js`, `js/wizard-steps.js`, `tests/e2e/test_guide_blocks_e2e.py` |
| Admin shell | `#content`, `.nav-btn`, `.mobile-nav-btn`, `hx-push-url` hashes, the hash loaders | `highlightNav()` in `admin.html`, deep links |
| Home | `#nowPlayingContent`, `#latestInvitesContainer`, `#serverHealthContainer` (+ their `hx-trigger` polling), `#newInviteBtn`, `#invite-modal` | `home.html` JS, `tests/test_now_playing_errors.py` |
| What's new | `#whats-new` (and `#whats-new-body`), `#whats-new-loader`, `#whats-new-button`, `#account-menu-button`, `data-edition`, `data-seen-url`, `data-pending` | `js/pages/whats-new.js`, `tests/test_whats_new.py`, `tests/e2e/test_whats_new_e2e.py` |
| Invitations | `#invite-dialog`, `#inviteModalContent`, `#invite-error` (`js/pages/invite-sheet.js`), the `HX-Target` switch in `modals/invite.html`, `/invite/table` filters | `tests/test_invite_table_*.py`, `tests/test_invite_library_*.py` |
| Users | `#server_filter`, `#search_query`, `#order_sel`, `#users_page`, `refreshUserTable` trigger, `/hx/users/sync`, `#delete-failed-dialog` | `users.html`, `tests/test_user_*.py` |
| Person page | `#person-page`, `#enable-dialog`, `#enable-error`, `#delete-user-dialog`, `usersRemoved` trigger, `[data-kept-person]`, `[data-delete-problem]` | `js/pages/person.js`, `_partials/delete_failed.html`, `_partials/enable_user_modal.html`, `tests/e2e/test_delete_refused_e2e.py`, `tests/e2e/test_person_page_e2e.py` |
| Settings | `#tab-body`, every tab `hx-get` URL, `#create-server-modal`, `#step-modal` | `tests/e2e/test_auth_flows_csrf_e2e.py`, settings JS |
| Setup wizard | `#setup-progress`, `#setup-server-form`, the `server_type` radios, `#api_key`, `#api_key_plex`, `[data-plex-signin]`, `#plex-signin-status`, `#server_name`, `#connection-result`, `#setup-libraries`, `#link`, `#setup-cloud-drawing`, `#setup-summary`, the `#setup-*` buttons (also `#setup-cloud-continue` and `#setup-cloud-link` of `/setup/cloud`) | `tests/test_setup_wizard.py`, `tests/e2e/test_setup_wizard_e2e.py`, `js/pages/setup.js` |
| Login / profile | `#username`, `#password`, `#password-login`, `#passkey-login`, `#current-password`, `#new-password`, `#confirm-password`, `#password-result` | `tests/e2e/test_auth_flows_csrf_e2e.py`, `tests/test_passkey_2fa.py` |
| Everywhere | `#request-guard-banner`, the `csrf-token` meta tag | `request-guard.js`, `tests/e2e/test_request_guard_e2e.py` |

- Admin side after the redesign: the shell has no `.mobile-nav-btn`; each
  `.nav-btn` link has `data-nav-match` (the hashes that make it current)
  and gets `aria-current="page"`. `#invite-modal`, `#invite-dialog` and
  `#inviteModalContent` (the create-invite sheet) are in `admin.html`.
  People is `/users`, `/invites` and `/expired-users` (hashes `#users`,
  `#invites`, `#expired`); the person page is `/user/<id>` (hash
  `#user/<id>`). Servers is `/settings/servers` (hash `#servers`);
  `#create-server-modal` is the body of its dialog.
- Admin navigation links: `href="#hash"`, `hx-get`, `hx-target="#content"`
  and `hx-push-url="#hash"`. `js/pages/admin-shell.js` cancels the native
  jump to the hash (one history entry per click), loads the section of the
  hash on Back and Forward (`data-section-hash` on the loaders of
  `admin.html`), and moves the focus to the new `<h1>` when the focused
  link went away. The shell has `hx-history="false"`: htmx keeps no
  snapshot of admin pages.
- Do not put `hx-select` (or another inherited `hx-*` attribute) on an
  element that has htmx buttons or links inside it: they inherit it. Put
  a reloader on an empty child with `hx-target` (see `#person-page`).
- An htmx endpoint returns a fragment, not a page with `base.html`.
- A GET request never changes data (`tests/test_get_routes_read_only.py`).
- In an attribute, write a JSON value with `| tojson | forceescape` (see the
  hash loader in `admin.html`).

## CSRF

- A plain POST form needs the `csrf_token` field: use the `form` macro, or
  `{{ csrf_token() }}` in a hidden input. htmx and `fetch()` requests get the
  token as a header from `request-guard.js`, which `base.html` loads.
- Run `tests/test_csrf_templates.py` after each template change.

## Translations

- Wrap every user-facing text in `_()`. For a count, use `ngettext()` with
  `%(num)d`; never build a plural from strings.
- Keep the existing msgid when the text still fits, so that the current
  translations stay.
- Pass texts to JS in `data-*` attributes, not in JS strings.
- Dates: use the `localized_date` filter.
- Layout uses logical properties (`ms-`, `pe-`, `start-`, `text-start`), so
  RTL languages (he, fa) work. `<html>` has `lang` and `dir`.

## Emails

The emails (`app/templates/email/`, sent by `app/services/email.py`) look like
the public pages: `layout.html` is the card, `macros.html` has the button and
the details. Mail clients know much less CSS than browsers:

- The inline styles are the phone layout in the light theme, and must be
  enough alone: some clients drop the `<style>` elements, which add the wide
  layout (from 480 px) and the dark theme.
- Use tables, not flex or grid. Before you use a CSS property, look it up on
  caniemail.com (Gmail and Outlook are the strict ones).
- The colours are copies of the tokens in `style.css`
  (`tests/test_user_email_notifications.py` compares them). An element with a
  colour also has the class of its token, for the dark theme.
- Images are PNG files, only with `inline_image('img/...')`: the email then
  carries the file. Clients block SVG files, and Wizarr often has no public
  address. `scripts/render_email_images.py` makes the files in
  `static/img/email/`. The email must also be clear without its images.
- There is no request, so no `url_for()`. Never show the internal `url` of a
  server; `server_url` is its public address, or nothing.
- The guest chooses the username. Use it only after `_safe_name()`: mail
  clients make a link of a name with a dot.
- Each email has a text version (`.txt`) with the same content.
- Check an email at 320 px, with a long username and address, in both themes.

## Accessibility and mobile

- Mobile first: write the phone layout, then add `sm:`, `md:`, `lg:`.
  Check each page at 390 x 844.
- Touch targets are 44 px or more (`.btn`, pressable `.chip`, the label row
  of `checkbox` and `toggle`). Inputs have 16 px text.
- Every interactive element has a visible focus ring (`outline-ring`).
- An icon-only button has a label (`icon_button` requires one).
- Colour is never the only signal: a badge has a text, an error has a text.

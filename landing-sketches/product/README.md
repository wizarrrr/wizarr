# Landing sketch: product

A throwaway design sketch for wizarr.dev. Open `index.html` with a double-click. It has no build step and works offline (only the external links need a network).

Base: `origin/main` at `c05a5cd78`.

## Stance

Install it. A calm product page in the style of Linear: a self-hoster can copy the compose file from the first screen, and the rest of the page answers "what do I get?".

## Key choices

- **Layout**: the headline is on the left and the install panel is on the right. On 1440x900, the full snippet, the start command and the top of the Home screenshot are above the fold. On 390x844, the headline, "Read the docs", Copy and most of the snippet are above the fold. Below: How it works, Features, Supported servers, FAQ, Sponsors, footer. The sections use different forms (demo, two large cells and a text grid, table, list), not one repeated card.
- **Type**: the font stack of the app. SF on Apple devices, self-hosted Inter on the others, no preload. One family, tight headings, 15 to 19 px text.
- **Colour**: the tokens of the app (`app/static/src/style.css`). A cool neutral base. Red is only for the actions (Copy, the buttons of the app mock), the two values that you must change in the snippet, and the progress of the guest. "Read the docs" is black, so that Copy is the main action.
- **Interaction**:
  - The Copy button copies the visible tab (Docker Compose or `docker run`).
  - How it works is one connected demo. The server of step 1 and the limits of step 2 change the guest page of step 3. The guest page has the words of the app and the default steps of `wizard_steps/`.
  - The theme follows the system. The button in the header overrides it, and the page keeps the choice. The screenshots change with the theme.
  - Motion is only for state changes. It is off with `prefers-reduced-motion`.

## Trade-offs

- **Strong at**: a fast install, trust (a real compose file, the real UI, an honest "not yet" for Navidrome), and answers for a careful self-hoster.
- **Weak at**: emotion. It does not show the joy of a movie night, and it has no video. A visitor who does not know Docker sees code first. A calm style is also less easy to remember.
- The demo is HTML, not a capture. When the invite page of the app changes, someone must update it.
- On a phone the three steps are in one column, so the visitor does not see step 3 change while they use step 2.

## Facts and sources

| Claim | Source |
| --- | --- |
| Features | `README.md`, "Major Features" |
| Snippets | `docs/getting-started/installation.md`, the same as docs.wizarr.dev. Changes: no comments, and no `DISABLE_BUILTIN_AUTH=false` (it is optional and `false` is the default) |
| Image, port, volume | `unraid.xml`, `Dockerfile`, `app/config.py` (`/data` contains `/data/database`). The registry has `latest` for amd64 and arm64 |
| 25 translations | 25 folders in `app/translations` |
| "When access ends" | `app/services/expiry.py` (`get_server_disable_capabilities`), `app/forms/general.py` |
| "Guest steps" | the folders in `wizard_steps/` (Drop has none) |
| Guest accounts | `app/templates/invite.html` (Plex sign-in, or a form) |
| Existing users | `list_users` in `app/services/media/client_base.py` |
| Licence | `LICENSE.md` |

## Points for the maintainer

- The compose example in the docs has no `restart: unless-stopped`, but the `docker run` example has it. The sketch copies both as they are.
- RomM gives access to all its platforms (`app/services/media/romm.py`), and Drop has no libraries. The library limit does not apply there, so the demo hides it for these two.
- The app has a Plus module (`WIZARR_PLUS_ENABLED`). The FAQ says only that Wizarr is open source under the MIT licence. It does not say that nothing is paid.

## Files

- `desktop.png`, `desktop-full.png`, `desktop-dark.png`, `phone.png`, `phone-full.png`: Playwright WebKit on macOS, from `file://` (SF).
- `shots-chromium/`: the same views in Playwright Chromium on Linux, from a local HTTP server (Inter).
- `assets/screens`: `home` is the file from `screenshots/`. `invitation` and `person` are crops of `create-invitation` and `person`.
- `assets/posters`: Blender open movies, CC BY, credited in the footer.
- `assets/sponsors/elfhosted.svg`: a local copy of the logo that `README.md` links to.
- `assets/fonts`: Inter 5.3.2 from the build of the app, with its licence.

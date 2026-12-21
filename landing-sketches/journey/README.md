# Landing sketch: journey

A throwaway design sketch for the wizarr.dev apex. It is not app code.
Base: `origin/main` at `c05a5cd78`.

Open `index.html` with a double-click. There is no build step. The page works
offline, except for the external links.

## Stance

The page tells one story. You send a link, and we follow the guest, Maya, from
the link to the film. The visitor learns what Wizarr does from what happens on
Maya's phone. Maya is the same fictional person as in the app screenshots.

## Key choices

- **Layout:** a split screen. The text is at the left. At the right, one phone
  stays in a full-height "room" for the hero and all five steps. The admin
  screens slide in next to the phone when the step is about you (steps 1, 3
  and 5). In step 5 the phone turns to landscape and the film starts.
- **Rail:** the line at the left connects the persons, not numbers: You, Maya,
  Wizarr, Maya, then You and Maya. The red part follows the scroll position.
- **Colour:** the colour tokens of the app. The room is Wizarr red
  (`#d92b42`) when the link is sent, neutral for the admin view, and lit by
  blurred poster colours for Maya's view. The video has a dark room in both
  themes.
- **Type:** the font stack of the app: SF on Apple devices, self-hosted Inter
  on the others, no preload. One family, with large bold headings.
- **Phone screens:** the wizard step is the real `wizard-phone` screenshot.
  The admin screens are crops of the real screenshots. The invite page, the
  "Complete your access" page and the request step are HTML copies of the app
  templates, so they are sharp and follow the theme. The chat and the film
  player are generic mocks.
- **Interaction:** the buttons in the phone work (link, Join Server, Continue,
  Next, Finish) and take the visitor to the next step. There is also a theme
  toggle, Compose / Docker CLI tabs and a copy button.

## Modes

| Mode | Behaviour |
| --- | --- |
| Desktop, 1000 px or more | One sticky phone. The screens cross-fade. |
| Phone and tablet | Each step has its own phone, not sticky. |
| Reduced motion, or no JavaScript | Each step has its own phone. No motion. |

## Strong at

- A visitor who does not know Wizarr sees the full result, step by step.
- It shows both sides: what the guest does, and what the admin sees.
- It shows real screens, and the hero shows the invite page immediately.

## Weak at

- The page is long: about 7 screens of story before the video and the install
  snippet. The red "Install Wizarr" button in the hero is the short way.
- Features that are not in the story (API, notifications, LDAP) get only one
  list near the end.
- The stage needs care when the app UI changes: 3 screens are HTML copies.
- The `create-invitation` screenshot shows a Jellyfin-only preview, but the
  story uses Plex and Jellyfin. A new capture with two servers would fix it.
- The HTML copy of the invite page does not have the app line "Join the
  ultimate media server experience."

## Facts and sources

- Features: `README.md` "Major Features" on `main`.
- Snippets: `docs/getting-started/installation.md`, character for character.
  The image name is also in `unraid.xml`, the port in the `Dockerfile`, and
  the `/data` path in `app/config.py` and `docker-entrypoint.sh`.
- Invite flow for Plex and Jellyfin: `app/templates/invite.html`,
  `app/templates/choose-password.html`, `app/blueprints/public/routes.py`.
- Request step: the `overseerr_requests` preset in
  `app/services/wizard_presets.py` (short version).
- Video: `promo/out/wizarr-launch-discord.mp4`, encoded again at 720p. The
  length is 72.0 s.

## Assets

- `assets/shots/`: crops of `screenshots/*.webp` (light and dark).
- `assets/posters/`: Blender open-movie posters, CC BY. The credits are in the
  footer of the page.
- `assets/logos/`: from the app, plus the two sponsor logos of `README.md`.
- `assets/fonts/`: Inter from the app build, with its licence.

## Screenshots

WebKit files are next to `index.html`. Chromium files are in
`shots-chromium/`.

- `desktop.png`, `desktop-dark.png`, `phone.png`: the first screen.
- `desktop-full.png`: the full page in reduced-motion mode. In the normal mode
  a full-page image shows the sticky phone only one time.
- `desktop-story.png`: the normal mode at each scroll position of the story.
- `phone-full.png`: the full page on a phone.

# Landing sketch: "journey"

A throwaway design sketch for the apex of wizarr.dev. It is one of three
variants. No app code is changed. Base: `origin/main` at `d3d7d3491`.

Open `index.html` with a double-click. There is no build step and the page
works offline (the external links need a network).

## Stance

Follow a guest. The page tells one invitation as a story, with
scrollytelling: the visitor scrolls through five steps, from the admin who
sends one link to the guest who watches.

1. You create an invitation.
2. Your guest opens the link.
3. Wizarr creates their account.
4. A short wizard shows them what to do next.
5. They are watching, and you see it on Home.

The launch video closes the story. The install snippet and the link to the
documentation come after it.

## Key choices

**Layout**

- Hero: the headline on the left, and "the invitation link" as an object on
  the right, on a wall of Blender open-movie posters (the same idea as the
  invite page of the app).
- Story: the steps are on the left, on a rail that fills in red as you
  scroll. A sticky device is on the right. A label above the device says
  who holds it: "Your screen" or "Your guest's phone".
- The device is a phone for the guest steps (2, 3, 4). For the admin steps
  (1, 5) it becomes wider, because the screenshots on `main` are desktop
  captures and a crop with a phone ratio cuts the text.
- Phone layout (below 960 px): one column. Each step has its own device
  below the text. Nothing is sticky.
- Without JavaScript the page uses the phone layout at all widths.

**Type**

- The font stack of the app, unchanged: `-apple-system, BlinkMacSystemFont`
  first, then the self-hosted `Inter Variable` (the Latin file of the app,
  with its `unicode-range`). There is no preload, so Apple devices show SF
  and do not download Inter.
- Large, tight headings (weight 700 to 750, letter-spacing -0.03em to
  -0.04em) and muted body text, as in the redesigned app.

**Colour**

- All colours come from the tokens in `app/static/src/style.css`: canvas,
  surface, text, and the Wizarr red (`#fe4155` for decoration, `#d92b42`
  for filled buttons, `#c41f37` / `#ff7a88` for red text in light / dark).
- Red marks the path of the invitation: the rail, the active step numbers,
  the two words in the headline and the primary buttons.
- Light and dark follow `prefers-color-scheme`. A toggle in the header
  changes the theme and keeps the choice in `localStorage`. Each screenshot
  has a light and a dark file.

**Interaction**

- Scroll: the content of the device cross-fades between the steps, and the
  width of the device changes between phone and screen.
- Theme toggle.
- Install snippet: two tabs (Docker Compose, Docker CLI; arrow keys work)
  and a copy button that copies the visible tab.
- `prefers-reduced-motion`: no cross-fade, no change of width in motion, no
  drift of the poster wall, no smooth scroll. The content changes at once.

## Content sources

- Feature claims: `README.md` "Major Features" on `main`.
- Install snippet: `docs/getting-started/installation.md`. Image
  `ghcr.io/wizarrrr/wizarr`, port `5690` and volume `/data` agree with
  `Dockerfile`, `docker-entrypoint.sh` and `unraid.xml`. `PUID`, `PGID` and
  `TZ` are in the documentation.
- Screenshots: crops of `screenshots/*.webp` (create-invitation, invite-page,
  home) and `wizard-phone` unchanged.
- Step 3 has no screenshot on `main`. The device shows an illustration in
  the style of the app, and the caption says so.
- Server logos: `app/static/img/svg-logos/`. The app has four logos; the
  other servers use the same generic icon that the app uses.
- Video: `assets/wizarr-launch-720p.mp4`, a 720p H.264 cut of
  `wizarr-launch-discord.mp4`. Length: 1 min 12 s (72.0 s). Size: 3.9 MB.
- Posters and music: credits are in the footer, from `promo/CREDITS.md`.
- The Elfhosted logo is a local copy of the file that `README.md` links to.

## Trade-offs

Strong at:

- A visitor who does not know Wizarr understands the product in one scroll,
  from the point of view of the guest and of the admin.
- Each step shows a real screen, so the page also shows the redesigned UI.
- It answers "what does my guest see?", which a feature list does not.

Weak at:

- It is long. A visitor who only wants the install command must scroll past
  the story or use the "Install with Docker" button.
- The feature list is small and late on the page. People who compare tools
  by features get less from this variant.
- The story needs a tall window. On a short and wide window the device is
  small.
- Two of the five screens are crops of desktop pages, and one is an
  illustration.

## Screenshots

Rendered with Playwright, with reduced motion on.

- WebKit: `desktop.png`, `desktop-full.png`, `phone.png`, `phone-full.png`,
  `desktop-dark.png` (next to `index.html`).
- Chromium: the same names in `shots-chromium/`.
- The PNG files use a 256-colour palette to keep the folder below 8 MB.
- In `desktop-full.png` the sticky device is visible only at step 1: a
  full-page capture has one scroll position.

## Not verified

- Inter on a device without SF: both test browsers ran on macOS and used
  the system font. The font file loads (checked with `document.fonts.load`).
- The copy button in WebKit: the label changes to "Copied", but the test
  did not read the clipboard. In Chromium the clipboard has the snippet.

# Landing sketch: cinema

A throwaway design sketch for wizarr.dev. Base: `origin/main` at `d3d7d3491`.
Open `index.html` with a double-click. There is no build step.

## Stance

Show it. The page looks like the app's Cinema redesign: dark, poster wall,
large type, the real screens. The visitor sees the guest invitation before
they read about it.

## Key choices

- **Layout.** The hero is the app's invite page: a slow poster wall (Blender
  open movies) behind a live copy of the invite card, with the headline on
  the left. Then, in this order: the admin screens (Home with "Needs you",
  large), the features in six short groups, the supported servers, the promo
  video, the install snippet, community and sponsors, and the footer.
- **Type.** The font stack of the app: `-apple-system, BlinkMacSystemFont`,
  then the app's self-hosted Inter Variable (latin, optical size), no preload.
  Apple devices show SF and do not load the font file. Headlines are large
  and tight (up to 76 px, weight 700). Body text is 16 to 20 px.
- **Colour.** The `.dark` tokens of `app/static/src/style.css`: canvas
  `#0a0c10`, surfaces, `--c-accent #fe4155` for dots and bullets,
  `--c-accent-fill #d92b42` for buttons, `--c-accent-text #ff7a88` for small
  red text. The page is dark only. `prefers-color-scheme` does not change it.
- **Interaction.**
  - "Join Server" on the card plays the guest flow in the card: account
    form, app downloads, done. Each step goes on by itself, and its button
    skips ahead. "Play again" starts it again. With `prefers-reduced-motion`,
    nothing moves by itself: the visitor selects each button.
  - Screens: six tabs (Home, People, Person, Create invitation, Servers,
    Setup wizard) and a Dark/Light switch that changes all app screenshots.
  - Install: Docker Compose and Docker CLI tabs, and a Copy button (with a
    fallback for `file://`).

## Trade-offs

Strong at:

- A visitor understands the product in the first screen, without reading.
- It is the same look as the app, so the page and the product agree.
- Every claim is from README.md "Major Features" or from the screenshots.

Weak at:

- Dark only. A visitor who prefers light pages gets no light page.
- The hero is heavy: 84 poster tiles (11 files, 190 KB) and a long animation.
- On a phone, the wide admin screenshot is small. The headline and the card
  do not fit together above the fold: only the top of the card shows.
- Less text for search engines than a text-first page.
- Komga, Kavita, RomM, Drop and Navidrome have no logo in the app, so they
  get the app's generic server icon.

## Notes

- The demo card is a simplified copy. In the app, an invitation with a Plex
  server signs in with Plex first. The card leaves out the app's line "Join
  the ultimate media server experience." and the "!" of "Setup complete!".
- Install snippet: from `docs/getting-started/installation.md`, without the
  optional `DISABLE_BUILTIN_AUTH` line. Checked in the repo: image
  `ghcr.io/wizarrrr/wizarr` (release workflow), port 5690 (Dockerfile),
  `/data/database` inside the `/data` mount (entrypoint, `app/config.py`),
  `PUID`/`PGID` (entrypoint), `TZ` (`docker-compose.yml`).
- Video: `assets/video/wizarr-tour-720p.mp4` is a 720p re-encode of
  `wizarr-launch-discord.mp4` (H.264, 300 kbit/s, AAC). Length: 72 s.
- The Elfhosted logo is a local copy of the file that README.md links to.
- Screenshots: WebKit next to this file, Chromium in `shots-chromium/`.
  They are PNG files with a 256-colour palette to keep the folder small, so
  gradients show some bands. `desktop.png` uses a light colour scheme and
  `desktop-dark.png` a dark one: they are the same, because the page is dark
  only.

# Landing sketch: the "product" variant

A throwaway design sketch for wizarr.dev. Base: `origin/main` at `d3d7d3491`.
Open `index.html` with a double-click. There is no build step.

## Stance

"Install it." A calm product page in the style of Linear. A self-hoster who
knows Docker can install Wizarr from the first screen. The rest of the page
answers the questions that come before an install.

## Key choices

**Layout**

- Hero in two columns: headline, one line of text and two buttons on the
  left; the install snippet on the right. On a phone, the snippet comes
  before the buttons, so that it is on the first screen.
- One large Home screenshot under the hero. Its top edge is above the fold
  at 1440 x 900.
- Then: How it works (3 cards with cropped screenshots), a feature grid of
  12 cells with hairlines, the supported servers, the FAQ, the sponsors and
  the footer. White sections and cool grey bands alternate.

**Type**

- The font stack of the app: `-apple-system, BlinkMacSystemFont` first, then
  the self-hosted Inter (`assets/fonts/`, no preload). Apple devices show
  SF. The WebKit screenshots show SF; the Chromium ones (Linux) show Inter.
- Three sizes do the hierarchy: 56 px headline, 40 px section titles, 17 px
  card titles. Tight letter-spacing on the titles, muted grey body text.

**Colour**

- The colour tokens of the app (`app/static/src/style.css`): cool neutral
  surfaces, and one red. `#fe4155` is for the dot and the tab bar,
  `#d92b42` for the button fill, `#c41f37` (light) and `#ff7a88` (dark) for
  red text. Text contrast is AA.
- Light is the default. Dark follows `prefers-color-scheme`, and the button
  in the top bar changes it. The choice stays in `localStorage`.

**Interaction**

- Install tabs: Docker Compose and Docker CLI (arrow keys work).
- The Copy button copies the snippet of the open tab, and shows "Copied".
- The theme toggle changes the page and each screenshot (light and dark
  pairs).
- The FAQ uses `<details>`: it works without JavaScript.
- Motion: only short colour transitions and smooth scroll, and only without
  `prefers-reduced-motion`.

## Sources of the claims

- Features and servers: README.md "Major Features" on main.
- Snippet: `docs/getting-started/installation.md`. The image
  `ghcr.io/wizarrrr/wizarr`, the port 5690 (`Dockerfile`) and `/data`
  (`app/config.py`, `docker-entrypoint.sh`) agree with the repo. The snippet
  keeps only `TZ` from the docs: the docs say that all variables are
  optional. `--restart unless-stopped` is in the Docker CLI example of the
  docs.
- FAQ: `LICENSE.md` (MIT), `app/config.py` (SQLite), the installation page
  (update commands, Unraid, `DISABLE_BUILTIN_AUTH`), `app/translations`
  (25 folders).
- Server icons: `app/static/img/svg-logos/` has four logos. The other
  servers use the "server-stack" icon, as the app does.
- The Elfhosted logo is a local copy of the URL in README.md.

## Trade-offs

Strong at:

- The install path. The snippet, the copy button and the docs link are on
  the first screen, on desktop and on a phone.
- Trust for a technical reader: real screenshots, exact claims, no numbers
  that nobody can verify.
- Low cost: one HTML file, about 0.5 MB of assets, no framework.

Weak at:

- Emotion. It does not show the moment when a guest opens the link. The
  promo video and the poster wall are not in this variant.
- A reader who does not know Docker. The hero speaks to the admin first.
- Five servers have no logo of their own (the app has none), so the server
  grid looks uneven.
- The step crops are small parts of large screenshots. Their text is small.

## Files

- `index.html`: the page (CSS and JS inline).
- `assets/`: logo, favicon, Inter, 8 screenshots, 4 server logos, 2 sponsor
  logos.
- `desktop.png`, `desktop-full.png`, `phone.png`, `phone-full.png`,
  `desktop-dark.png`: WebKit (Playwright 1.66.1, from `file://`).
- `shots-chromium/`: the same five from Chromium (the remote browser, from
  a local HTTP server).
- `phone.png` has a device scale factor of 2. The full-page shots have a
  scale factor of 1 and a palette of 256 colours, so that each file is
  below the 500 KB limit of the pre-commit hook. Their gradients show light
  bands; the page does not.

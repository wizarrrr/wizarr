# Landing sketch: cinema

A throwaway sketch for `wizarr.dev`. Base: `origin/main` at `c05a5cd78`.
Open `index.html` with a double-click. There is no build step.

## Stance

Show it. The first screen is the page that the guest opens: the poster wall
and a live invite card, in the Cinema look of the app. The page is dark only.

## Key choices

- **Hero.** The headline is at the bottom left, as the title of a film. The
  invite card is at the right. The wall drifts as in the app (120 s).
- **The one big effect.** The wall is dim while the guest is outside. When the
  demo gets to "You're all set", the lights of the wall come up.
- **Demo.** Join Server plays the steps: account form, app downloads, done. It
  takes about 10 seconds. A line below the card tells the admin what Wizarr
  does in each step. Pause, Previous, Next and Play again work.
- **Layout.** Large left-aligned headings and few boxes. The Home screenshot is
  1280 px wide. Four more screenshots are in a strip that scrolls sideways. The
  other features are six short text groups.
- **Type.** The font stack of the app: SF on Apple devices, Inter on the other
  devices. The Latin file of Inter is in `assets/fonts/`, with no preload.
- **Colour.** The `.dark` tokens of `app/static/src/style.css`. Red is only for
  the main buttons and the progress bar.
- **Screenshots.** A Dark/Light switch below the Home screenshot changes all
  the app screenshots.
- **Reduced motion.** The wall does not move. The demo does not play by itself:
  the buttons change the step, and the form is already full.

## Trade-offs

Strong at:

- A visitor understands the product in some seconds, without text.
- It looks the same as the app, so the first start is no surprise.
- It works well for a link in a chat or on a forum.

Weak at:

- The install snippet is far down (the sixth section). A person who knows
  Wizarr must scroll or use "Get started".
- There is no light page. In a bright room, dark screenshots are less clear.
- The strip hides two of its four screenshots until you scroll it.
- Five servers have the same generic icon, because the app has no logo for
  them (Komga, Kavita, RomM, Drop, Navidrome).
- It depends on the posters. Without them, the hero is an empty dark area.

## Differences from the app

- The app shows "Join Server" for Plex invitations and "Accept Invitation" for
  Jellyfin. The demo is a Jellyfin invitation with "Join Server", because the
  brief asks for Join and for an account form.
- The card has no "Join the ultimate media server experience." line, because
  the brief does not permit that word.
- The two password fields are side by side, and the fields are not real
  inputs. Nobody can type a password into the sketch.

## Sources

- Install snippet: `docs/getting-started/installation.md`, without the optional
  `DISABLE_BUILTIN_AUTH` line (its default is `false`). The image, port 5690
  and `/data` agree with `Dockerfile`, `unraid.xml` and `app/config.py`.
- Video: `wizarr-launch-discord.mp4`, encoded again to 1280x720, 2.1 MB. Its
  length is 72.0 s (1:12). `preload="none"`: it loads only after a click.
- Posters: Blender open movies, CC BY. The full credits are in the footer.
- Elfhosted logo: a local copy of the URL in the main `README.md`, so that the
  page works offline.
- Icons: the server logos of the app and Heroicons (MIT). Inter: SIL Open Font
  License, text in `assets/fonts/`.

## Screenshots

- WebKit, on macOS, from `file://`: `desktop.png`, `desktop-full.png`,
  `phone.png`, `phone-full.png`, `desktop-dark.png`. The font is SF.
- Chromium, on Linux, from a local HTTP server: the same names in
  `shots-chromium/`. The font is Inter.
- `desktop-dark.png` is the same as `desktop.png`, because the page is dark
  only. All files have a reduced colour palette, to keep the folder small.

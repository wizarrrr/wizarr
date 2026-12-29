/**
 * The "Get the app" block of a guide step (wizard/widgets/get_the_app.html).
 *
 * It puts the device of the guest first and large ("On this device"). The
 * TVs come next, because many guests join on the phone and watch on the TV.
 * On a computer, the first choice is the browser. The other devices stay in
 * the list.
 *
 * The page has the full list: for an unknown device this script changes
 * nothing. It reads only what the browser says about itself. It sends no
 * request.
 */
const COMPUTERS = ['windows', 'mac', 'linux', 'chromebook'];

/** The data-device of this device, or '' for an unknown one. */
function thisDevice() {
    const { userAgent, maxTouchPoints } = navigator;
    // A TV and a game console, and an Amazon tablet: it has no Google Play.
    if (/Smart-?TV|Android ?TV|GoogleTV|AppleTV|\bTV\b|\bAFT|CrKey|Web0S|Tizen|Xbox|PlayStation|Silk\/|\bKF[A-Z]{2}/i.test(userAgent)) return '';
    if (/iPhone|iPod/.test(userAgent)) return 'iphone';
    if (/iPad/.test(userAgent)) return 'ipad';
    if (/Android/.test(userAgent)) return 'android';
    if (/Windows NT/.test(userAgent)) return 'windows';
    // An iPad says that it is a Mac, but a Mac has no touch screen.
    if (/Macintosh/.test(userAgent)) return maxTouchPoints > 1 ? 'ipad' : 'mac';
    if (/CrOS/.test(userAgent)) return 'chromebook';
    // An Android phone that asks for the desktop site says "Linux".
    if (/Linux/.test(userAgent)) return maxTouchPoints > 1 ? '' : 'linux';
    return '';
}

function showThisDevice(block) {
    const device = thisDevice();
    const isComputer = COMPUTERS.includes(device);
    const place = block.querySelector('[data-this-device]');
    const item = device && block.querySelector(`[data-device="${device}"]`);
    const browserItem = isComputer && block.querySelector('[data-device="browser"]');
    if (!place.hidden || (!item && !browserItem)) return;

    const appLink = place.querySelector('[data-app-link]');
    const browserLink = place.querySelector('[data-browser-link]');
    const name = place.querySelector('[data-device-name]');
    if (item) {
        appLink.href = item.querySelector('a').href;
        name.textContent = item.querySelector('[data-label]').textContent;
    }
    appLink.hidden = !item;
    name.hidden = !item;
    if (browserLink) browserLink.hidden = !browserItem;
    // One large button: the browser, or the app.
    if (browserItem) appLink.classList.replace('btn-primary', 'btn-secondary');

    [item, browserItem].forEach((found) => found && found.remove());
    const groups = block.querySelector('[data-device-groups]');
    const tvs = groups.querySelector('[data-device-group="tv"]');
    if (tvs) groups.prepend(tvs);
    place.hidden = false;
}

function start(root) {
    root.querySelectorAll('[data-get-the-app]').forEach(showThisDevice);
}

start(document);
// htmx brings the next step.
document.body.addEventListener('htmx:load', (event) => start(event.target));

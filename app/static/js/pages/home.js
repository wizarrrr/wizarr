/**
 * Home (admin/home.html and its cards).
 *
 * - The Now Playing cards: the time and the progress bar of a playing
 *   session move each second, until the next refresh of the cards.
 * - A poster that does not load gets its fallback (data-fallback-src).
 * - dismissible: a notice that the admin can close; the choice stays in
 *   localStorage under data-dismiss-key.
 */
function register() {
    window.Alpine.data('dismissible', () => ({
        shown: true,
        key: '',
        init() {
            this.key = this.$el.dataset.dismissKey;
            this.shown = !localStorage.getItem(this.key);
        },
        dismiss() {
            this.shown = false;
            localStorage.setItem(this.key, '1');
        },
    }));
}

if (window.Alpine) register();
else document.addEventListener('alpine:init', register);

let timers = [];

function clock(ms) {
    const seconds = Math.floor(ms / 1000);
    return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

function startTimers(root) {
    timers.forEach(clearInterval);
    timers = [];
    root.querySelectorAll('.now-playing-card[data-session-state="playing"]').forEach((card) => {
        const duration = parseInt(card.dataset.sessionDuration, 10) || 0;
        const start = parseInt(card.dataset.sessionPosition, 10) || 0;
        if (!duration) return;
        const since = Date.now();
        const time = card.querySelector('.session-time-display');
        const bar = card.querySelector('.session-progress-bar');
        const timer = setInterval(() => {
            const position = start + Date.now() - since;
            if (position >= duration) {
                clearInterval(timer);
                return;
            }
            if (time) time.textContent = `${clock(position)} / ${clock(duration)}`;
            if (bar) bar.style.width = `${Math.min((position / duration) * 100, 100)}%`;
        }, 1000);
        timers.push(timer);
    });
}

document.addEventListener('htmx:afterSwap', (event) => {
    if (event.detail.target.id === 'nowPlayingContent') startTimers(event.detail.target);
    else if (!document.getElementById('nowPlayingContent')) {
        timers.forEach(clearInterval);
        timers = [];
    }
});

// "error" does not bubble: listen in the capture phase.
document.addEventListener('error', (event) => {
    const img = event.target;
    if (img.tagName === 'IMG' && img.dataset.fallbackSrc) {
        img.src = img.dataset.fallbackSrc;
        delete img.dataset.fallbackSrc;
    }
}, true);

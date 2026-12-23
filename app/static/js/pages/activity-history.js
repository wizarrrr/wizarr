/**
 * History tab of the Activity page (activity/history_tab.html and
 * activity/_activity_table.html).
 *
 * - The filters and the page buttons load #activity-table-container again.
 * - A poll of activity.activity_summary loads the table again when a session
 *   starts or ends. While the session dialog is open, the table stays and
 *   "Updates ready" shows; the table loads when the dialog closes.
 * - The live timers of the active sessions count up each second.
 *
 * The listeners are on the document, so they work each time htmx loads the
 * tab again.
 */
const POLL_MS = 15000;
const state = { timer: null, lastSummary: null, inFlight: false, pending: false };

function history() {
    return document.querySelector('[data-activity-history]');
}

function value(id) {
    return document.getElementById(id)?.value.trim() ?? '';
}

function params(page) {
    const query = new URLSearchParams();
    const filters = { user_name: 'user-search', server_id: 'server-filter', media_type: 'media-type-filter' };
    Object.entries(filters).forEach(([name, id]) => {
        if (value(id)) query.set(name, value(id));
    });
    const [sortBy, sortDirection] = value('sort-order').split(':');
    if (sortBy) query.set('sort_by', sortBy);
    if (sortDirection) query.set('sort_direction', sortDirection);
    if (page) query.set('page', page);
    return query;
}

function setPending(pending) {
    state.pending = pending;
    const indicator = document.getElementById('activity-refresh-pending');
    if (indicator) indicator.hidden = !pending;
}

function refresh({ page, manual } = {}) {
    const root = history();
    if (!root) return;
    const query = params(page).toString();
    window.htmx.ajax('GET', root.dataset.gridUrl + (query ? `?${query}` : ''), {
        target: '#activity-table-container',
    });
    setPending(false);
    if (manual) state.lastSummary = null;
}

function detailOpen() {
    return Boolean(document.getElementById('session-detail')?.open);
}

// Filters and pages.
let searchTimer = null;
document.addEventListener('input', (event) => {
    if (event.target.id !== 'user-search') return;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => refresh({ page: 1 }), 300);
});

document.addEventListener('change', (event) => {
    if (event.target.matches('#server-filter, #media-type-filter, #sort-order')) refresh({ page: 1 });
});

document.addEventListener('click', (event) => {
    if (event.target.closest('#activity-refresh-button')) {
        refresh({ manual: true });
        return;
    }
    const pager = event.target.closest('[data-activity-page]');
    if (pager && history()) refresh({ page: Number(pager.dataset.activityPage) });
});

// "close" does not bubble, so listen in the capture phase.
document.addEventListener('close', (event) => {
    if (event.target.id === 'session-detail' && state.pending) refresh();
}, true);

// The poll.
function stopPolling() {
    clearInterval(state.timer);
    state.timer = null;
}

async function checkSummary() {
    const root = history();
    // Stop when the history tab is not on the page any more.
    if (!root || !document.getElementById('activity-table-container')) {
        stopPolling();
        return;
    }
    if (state.inFlight || document.visibilityState !== 'visible') return;

    state.inFlight = true;
    try {
        const response = await fetch(root.dataset.summaryUrl, { cache: 'no-store' });
        if (!response.ok) return;
        const data = await response.json();
        if (!data) return;
        if (!state.lastSummary) {
            state.lastSummary = data;
            return;
        }
        // Progress updates change latest_updated_at only. The table shows a
        // live timer for active sessions, so they do not need a reload.
        const last = state.lastSummary;
        const changed = data.active_sessions !== last.active_sessions
            || data.latest_session_id !== last.latest_session_id
            || data.latest_started_at !== last.latest_started_at;
        if (!changed) return;
        state.lastSummary = data;
        if (detailOpen()) setPending(true);
        else refresh();
    } catch (error) {
        console.debug('Activity summary poll failed', error);
    } finally {
        state.inFlight = false;
    }
}

function startPolling() {
    stopPolling();
    state.lastSummary = null;
    setPending(false);
    state.timer = setInterval(checkSummary, POLL_MS);
    checkSummary();
}

document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && state.timer) checkSummary();
});

// Live timers.
let timerInterval = null;

function formatElapsed(totalSeconds) {
    const seconds = Math.max(0, totalSeconds);
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    const rest = String(seconds % 60).padStart(2, '0');
    return hours > 0 ? `${hours}:${String(minutes).padStart(2, '0')}:${rest}` : `${minutes}:${rest}`;
}

function updateTimers() {
    const timers = document.querySelectorAll('[data-live-timer]');
    if (!timers.length) {
        clearInterval(timerInterval);
        timerInterval = null;
        return;
    }
    const now = Date.now();
    timers.forEach((timer) => {
        // The server sends UTC without a zone.
        const start = timer.dataset.startTime;
        const started = Date.parse(/(Z|[+-]\d\d:\d\d)$/.test(start) ? start : `${start}Z`);
        if (!Number.isNaN(started)) timer.textContent = formatElapsed(Math.floor((now - started) / 1000));
    });
}

window.htmx.onLoad((element) => {
    const has = (selector) => element.matches?.(selector) || element.querySelector?.(selector);
    if (has('[data-activity-history]')) startPolling();
    if (has('[data-live-timer]')) {
        updateTimers();
        timerInterval ??= setInterval(updateTimers, 1000);
    }
});

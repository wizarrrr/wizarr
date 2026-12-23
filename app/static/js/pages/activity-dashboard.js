/**
 * Charts of the Activity dashboard (activity/dashboard_tab.html).
 *
 * Chart.js comes from the CDN script of activity/index.html. The data comes
 * from the JSON tag #dashboard-chart-data. The colours come from the design
 * tokens (the --c-* CSS variables), so the charts are drawn again when the
 * theme changes. htmx can load the tab many times: each load draws new
 * charts, and the old charts are destroyed first.
 */
const DASHBOARD = '[data-activity-dashboard]';
const charts = new Set();

function token(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

// "#rrggbb" or "#rgb" with an alpha value. Other colour values stay as they are.
function withAlpha(colour, alpha) {
    let hex = colour.replace('#', '');
    if (!/^[0-9a-f]{3}([0-9a-f]{3})?$/i.test(hex)) return colour;
    if (hex.length === 3) hex = hex.replace(/./g, '$&$&');
    const [red, green, blue] = [0, 2, 4].map((start) => parseInt(hex.slice(start, start + 2), 16));
    return `rgba(${red}, ${green}, ${blue}, ${alpha})`;
}

function colours() {
    return {
        accent: token('--c-accent'),
        fg: token('--c-fg'),
        muted: token('--c-fg-muted'),
        subtle: token('--c-fg-subtle'),
        line: token('--c-line'),
        surface: token('--c-surface'),
        success: token('--c-success-dot'),
        warning: token('--c-warning-dot'),
        font: getComputedStyle(document.body).fontFamily,
    };
}

function formatter(options) {
    const lang = (document.documentElement.lang || '').replace('_', '-');
    try {
        return new Intl.DateTimeFormat(lang || undefined, { ...options, timeZone: 'UTC' });
    } catch {
        return new Intl.DateTimeFormat(undefined, { ...options, timeZone: 'UTC' });
    }
}

// Sunday first, as in the data (strftime %w). 1 January 2023 is a Sunday.
function weekdayLabels() {
    const format = formatter({ weekday: 'short' });
    return Array.from({ length: 7 }, (_, day) => format.format(Date.UTC(2023, 0, 1 + day)));
}

function hourLabels() {
    const format = formatter({ hour: 'numeric' });
    return Array.from({ length: 24 }, (_, hour) => format.format(Date.UTC(2023, 0, 1, hour)));
}

function readData(root) {
    const tag = root.querySelector('#dashboard-chart-data');
    if (!tag) return null;
    try {
        return JSON.parse(tag.textContent || '{}');
    } catch (error) {
        console.error('Activity dashboard: the chart data is not valid JSON', error);
        return null;
    }
}

function scales(c, { gridX = true } = {}) {
    const ticks = { color: c.muted, font: { family: c.font } };
    return {
        x: { grid: { display: gridX, color: c.line }, border: { color: c.line }, ticks },
        y: {
            beginAtZero: true,
            grid: { color: c.line },
            border: { display: false },
            ticks: { ...ticks, precision: 0 },
        },
    };
}

function baseOptions(c) {
    return {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
            legend: { display: false },
            tooltip: {
                backgroundColor: c.fg,
                titleColor: c.surface,
                bodyColor: c.surface,
                titleFont: { family: c.font },
                bodyFont: { family: c.font },
                displayColors: false,
            },
        },
    };
}

function draw(canvas, config) {
    if (!canvas) return;
    window.Chart.getChart(canvas)?.destroy();
    charts.add(new window.Chart(canvas, config));
}

// Destroy the charts of a tab that htmx has removed from the page.
function pruneCharts() {
    charts.forEach((chart) => {
        if (chart.canvas?.isConnected) return;
        chart.destroy();
        charts.delete(chart);
    });
}

function render(root) {
    const data = readData(root);
    if (!data || !window.Chart) return;
    pruneCharts();

    const c = colours();
    const label = data.sessions_label;
    const bar = { backgroundColor: c.accent, borderRadius: 4, maxBarThickness: 24 };

    draw(root.querySelector('#activity-time-chart'), {
        type: 'line',
        data: {
            labels: data.time_series_labels,
            datasets: [{
                label,
                data: data.time_series_data,
                borderColor: c.accent,
                backgroundColor: withAlpha(c.accent, 0.12),
                pointBackgroundColor: c.accent,
                pointRadius: 3,
                fill: true,
                tension: 0.3,
            }],
        },
        options: { ...baseOptions(c), scales: scales(c, { gridX: false }) },
    });

    const mediaOptions = baseOptions(c);
    mediaOptions.plugins.legend = {
        display: true,
        position: 'bottom',
        labels: { color: c.muted, font: { family: c.font }, usePointStyle: true },
    };
    mediaOptions.plugins.tooltip.displayColors = true;
    draw(root.querySelector('#media-distribution-chart'), {
        type: 'doughnut',
        data: {
            labels: data.media_type_labels,
            datasets: [{
                data: data.media_type_data,
                backgroundColor: [c.accent, c.success, c.warning, c.subtle, c.muted],
                borderColor: c.surface,
                borderWidth: 2,
            }],
        },
        options: mediaOptions,
    });

    const hours = hourLabels();
    const hourScales = scales(c, { gridX: false });
    hourScales.x.ticks = {
        ...hourScales.x.ticks,
        autoSkip: false,
        maxRotation: 0,
        callback: (_value, index) => (index % 4 === 0 ? hours[index] : ''),
    };
    draw(root.querySelector('#viewing-distribution-chart'), {
        type: 'bar',
        data: { labels: hours, datasets: [{ label, data: data.hourly_data, ...bar }] },
        options: { ...baseOptions(c), scales: hourScales },
    });

    draw(root.querySelector('#weekday-distribution-chart'), {
        type: 'bar',
        data: { labels: weekdayLabels(), datasets: [{ label, data: data.weekday_data, ...bar }] },
        options: { ...baseOptions(c), scales: scales(c, { gridX: false }) },
    });
}

function renderAll() {
    document.querySelectorAll(DASHBOARD).forEach(render);
}

// The CDN script of the Activity page loads after htmx has added the page.
function whenChartReady() {
    if (window.Chart) return Promise.resolve();
    return new Promise((resolve) => {
        const started = Date.now();
        const timer = setInterval(() => {
            if (window.Chart || Date.now() - started > 15000) {
                clearInterval(timer);
                if (window.Chart) resolve();
            }
        }, 100);
    });
}

window.htmx.onLoad((element) => {
    const roots = element.matches?.(DASHBOARD)
        ? [element]
        : Array.from(element.querySelectorAll?.(DASHBOARD) ?? []);
    if (roots.length) whenChartReady().then(() => roots.forEach(render));
});

// Draw the charts again with the colours of the new theme.
let dark = document.documentElement.classList.contains('dark');
new MutationObserver(() => {
    const now = document.documentElement.classList.contains('dark');
    if (now === dark) return;
    dark = now;
    if (window.Chart) renderAll();
}).observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });

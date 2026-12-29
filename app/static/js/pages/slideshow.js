/**
 * The "Slideshow" block of a guide step (wizard/widgets/slideshow.html).
 *
 * The browser scrolls the pictures (CSS scroll-snap), so a swipe works
 * without this script. The script adds the buttons, the keys (arrows, Home,
 * End) and the position ("2 of 5"). The slideshow never moves by itself.
 */
// The time without a scroll event after which the row stands still.
const SCROLL_END_MS = 120;
// The time in which a smooth scroll comes to its end.
const SMOOTH_SCROLL_MS = 1000;

function setUp(slideshow) {
    const row = slideshow.querySelector('[data-slides]');
    const controls = slideshow.querySelector('[data-slide-controls]');
    if (!controls || !controls.hidden) return;

    const slides = Array.from(row.children);
    const position = controls.querySelector('[data-slide-position]');
    const buttons = Array.from(controls.querySelectorAll('[data-slide-step]'));
    let current = 0;
    // Until this time, the row can be on its way to the current picture.
    let movingUntil = 0;

    function distance(slide) {
        return slide.getBoundingClientRect().left - row.getBoundingClientRect().left;
    }

    function setCurrent(index) {
        if (index !== current) {
            current = index;
            // The numbers of the text of the page, in its language.
            position.textContent = position.dataset.text
                .replace('987654321', String(index + 1))
                .replace('123456789', String(slides.length));
        }
        buttons.forEach((button) => {
            const next = current + Number(button.dataset.slideStep);
            // Not "disabled": the keyboard focus must stay on the button.
            button.setAttribute('aria-disabled', String(next < 0 || next >= slides.length));
        });
    }

    function show(index) {
        if (index < 0 || index >= slides.length) return;
        const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        // Not scrollBy(): it stops at the next picture (scroll-snap-stop).
        row.scrollTo({
            left: row.scrollLeft + distance(slides[index]),
            behavior: still ? 'instant' : 'smooth',
        });
        movingUntil = Date.now() + SMOOTH_SCROLL_MS;
        setCurrent(index);
    }

    buttons.forEach((button) => {
        button.addEventListener('click', () => show(current + Number(button.dataset.slideStep)));
    });

    row.addEventListener('keydown', (event) => {
        // In a right-to-left language, the next picture is to the left.
        const forward = getComputedStyle(row).direction === 'rtl' ? -1 : 1;
        const target = {
            ArrowRight: current + forward,
            ArrowLeft: current - forward,
            Home: 0,
            End: slides.length - 1,
        }[event.key];
        if (target === undefined || event.ctrlKey || event.metaKey || event.altKey) return;
        event.preventDefault();
        show(target);
    });

    // A swipe or a scroll: find the picture when the row stands still.
    let timer;
    function waitForTheEnd() {
        clearTimeout(timer);
        timer = setTimeout(() => {
            const distances = slides.map((slide) => Math.abs(distance(slide)));
            const nearest = distances.indexOf(Math.min(...distances));
            // A slow browser can stop between two frames of a smooth scroll.
            if (nearest !== current && Date.now() < movingUntil) waitForTheEnd();
            else setCurrent(nearest);
        }, SCROLL_END_MS);
    }
    row.addEventListener('scroll', waitForTheEnd, { passive: true });

    setCurrent(0);
    controls.hidden = false;
}

function start(root) {
    root.querySelectorAll('[data-slideshow]').forEach(setUp);
}

start(document);
// htmx brings the next step.
document.body.addEventListener('htmx:load', (event) => start(event.target));

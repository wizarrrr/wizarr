/**
 * Page module of the public pages (public/layout.html). It puts the posters
 * of the media server in the tiles of the poster wall. The wall is
 * decorative (aria-hidden); without posters, the tiles stay empty.
 */
const wall = document.querySelector('[data-poster-wall]');
if (wall) {
    fillPosterWall(wall);
}

async function fillPosterWall(wall) {
    let urls = [];
    try {
        const response = await fetch(wall.dataset.posterWall, {
            headers: { Accept: 'application/json' },
        });
        if (response.ok) {
            urls = await response.json();
        }
    } catch {
        return;
    }
    if (!Array.isArray(urls) || urls.length === 0) return;

    // 13 has no common factor with the usual list sizes, so tiles next to
    // each other get different posters.
    wall.querySelectorAll('[data-poster]').forEach((tile, index) => {
        const img = document.createElement('img');
        img.src = urls[(index * 13) % urls.length];
        img.alt = '';
        img.decoding = 'async';
        img.loading = 'lazy';
        img.className = 'size-full object-cover motion-safe:animate-rise';
        tile.append(img);
    });
}

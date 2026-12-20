const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

// Plus Jakarta Sans (SIL Open Font License 1.1): the faces that src/style.css
// declares, and the licence, which the OFL asks us to ship with the fonts.
const fontPackage = 'node_modules/@fontsource-variable/plus-jakarta-sans';
const fontFiles = ['latin', 'latin-ext', 'vietnamese'].flatMap(subset =>
    ['normal', 'italic'].map(style => `plus-jakarta-sans-${subset}-wght-${style}.woff2`)
);

const assets = [
    // Original assets
    { src: 'node_modules/sortablejs/Sortable.min.js', dest: 'js/sortable.min.js' },
    { src: 'node_modules/tiny-markdown-editor/dist/tiny-mde.min.js', dest: 'js/tiny-mde.min.js' },
    { src: 'node_modules/tiny-markdown-editor/dist/tiny-mde.min.css', dest: 'css/tiny-mde.min.css' },

    // Safe Vendor assets (to fix the White Screen of Death / WAF node_modules blocks)
    { src: 'node_modules/alpinejs/dist/cdn.min.js', dest: 'js/vendor/alpine.min.js' },
    { src: 'node_modules/@alpinejs/collapse/dist/cdn.min.js', dest: 'js/vendor/alpine-collapse.min.js' },
    { src: 'node_modules/flowbite/dist/flowbite.min.js', dest: 'js/vendor/flowbite.min.js' },
    { src: 'node_modules/htmx.org/dist/htmx.min.js', dest: 'js/vendor/htmx.min.js' },
    { src: 'node_modules/htmx-ext-preload/dist/preload.min.js', dest: 'js/vendor/htmx-preload.min.js' },
    { src: 'node_modules/animejs/dist/bundles/anime.umd.min.js', dest: 'js/vendor/anime.min.js' },
    // Only user-plex-login.html uses bowser (Plex OAuth headers).
    { src: 'node_modules/bowser/bundled.js', dest: 'js/vendor/bowser.min.js' },
    { src: 'node_modules/inapp-spy/dist/index.global.js', dest: 'js/vendor/inapp-spy.min.js' },
    ...fontFiles.map(file => ({ src: `${fontPackage}/files/${file}`, dest: `fonts/vendor/${file}` })),
    { src: `${fontPackage}/LICENSE`, dest: 'fonts/vendor/plus-jakarta-sans-OFL.txt' }
];

const isProduction = process.env.NODE_ENV === 'production' || process.env.DOCKER_BUILD === 'true';

console.log('📦 Starting cross-platform asset copy...');

assets.forEach(asset => {
    const srcPath = path.resolve(__dirname, asset.src);
    const destPath = path.resolve(__dirname, asset.dest);

    if (!fs.existsSync(srcPath)) {
        if (isProduction) {
            console.error(`❌ CRITICAL: Source file missing for production build: ${asset.src}`);
            process.exit(1); // Fails the build pipeline safely
        } else {
            console.warn(`⚠️ Warning: Source file not found: ${asset.src}. Skipping in dev mode.`);
            return;
        }
    }

    // Ensure destination directory exists
    const destDir = path.dirname(destPath);
    if (!fs.existsSync(destDir)) {
        fs.mkdirSync(destDir, { recursive: true });
    }

    try {
        fs.copyFileSync(srcPath, destPath);
        console.log(`✓ Copied ${asset.src} -> ${asset.dest}`);
    } catch (err) {
        console.error(`❌ Failed to copy ${asset.src}:`, err);
        process.exit(1);
    }
});

// The @font-face rules in css/main.css load ../fonts/vendor/<file>. Add the
// content hash of each file as "v", the same value that url_for('static')
// adds (app/static_assets.py). Then the preload link in base.html and the CSS
// use the same URL, and the browser keeps the font in its cache for one year.
// "npm run watch:css" writes main.css again without the hashes; then, in
// development only, the fonts revalidate and the preload loads a second copy.
function versionFontUrls() {
    const cssPath = path.resolve(__dirname, 'css/main.css');
    if (!fs.existsSync(cssPath)) {
        console.warn('⚠️ Warning: css/main.css not found. Run "npm run build:css" first.');
        return;
    }
    let missing = false;
    const css = fs.readFileSync(cssPath, 'utf8').replace(
        /(\.\.\/fonts\/vendor\/)([^)"'?\s]+)(\?v=[0-9a-f]*)?/g,
        (match, dir, file) => {
            const fontPath = path.resolve(__dirname, 'fonts/vendor', file);
            if (!fs.existsSync(fontPath)) {
                console.error(`❌ css/main.css loads fonts/vendor/${file}, but the file is missing`);
                missing = true;
                return match;
            }
            const hash = crypto.createHash('sha256').update(fs.readFileSync(fontPath)).digest('hex');
            return `${dir}${file}?v=${hash.slice(0, 12)}`;
        }
    );
    if (missing && isProduction) {
        process.exit(1);
    }
    fs.writeFileSync(cssPath, css);
    console.log('✓ Added the content hashes to the font URLs in css/main.css');
}

versionFontUrls();

console.log('✨ All assets copied successfully!');

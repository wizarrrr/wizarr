const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const assets = [
    // Original assets
    { src: 'node_modules/sortablejs/Sortable.min.js', dest: 'js/sortable.min.js' },
    { src: 'node_modules/tiny-markdown-editor/dist/tiny-mde.min.js', dest: 'js/tiny-mde.min.js' },
    { src: 'node_modules/tiny-markdown-editor/dist/tiny-mde.min.css', dest: 'css/tiny-mde.min.css' },

    // Safe Vendor assets (to fix the White Screen of Death / WAF node_modules blocks)
    { src: 'node_modules/alpinejs/dist/cdn.min.js', dest: 'js/vendor/alpine.min.js' },
    { src: 'node_modules/htmx.org/dist/htmx.min.js', dest: 'js/vendor/htmx.min.js' },
    { src: 'node_modules/htmx-ext-preload/dist/preload.min.js', dest: 'js/vendor/htmx-preload.min.js' },
    // Only the Plex sign-in of invite.html uses bowser (Plex OAuth headers).
    { src: 'node_modules/bowser/bundled.js', dest: 'js/vendor/bowser.min.js' },
    { src: 'node_modules/inapp-spy/dist/index.global.js', dest: 'js/vendor/inapp-spy.min.js' }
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
        if (destPath.endsWith('.js')) {
            // Some packages end with a sourceMappingURL comment, but the .map
            // file is not copied. The comment only makes the browser request
            // a map that does not exist.
            const code = fs.readFileSync(srcPath, 'utf8');
            fs.writeFileSync(destPath, code.replace(/\n?\/\/# sourceMappingURL=\S+\s*$/, '\n'));
        } else {
            fs.copyFileSync(srcPath, destPath);
        }
        console.log(`✓ Copied ${asset.src} -> ${asset.dest}`);
    } catch (err) {
        console.error(`❌ Failed to copy ${asset.src}:`, err);
        process.exit(1);
    }
});

// Self-hosted fonts. src/style.css can import the @font-face rules of a
// Fontsource package (see the "UI font" comment there). Tailwind keeps their
// URLs as url(./files/<file>), so copy each font file to css/files/ (the
// Docker build removes node_modules) with the licence of its package, which
// the SIL Open Font License asks us to ship. Then add the content hash of the
// file as "v", the same value that url_for('static') adds
// (app/static_assets.py): the browser keeps the font for one year.
// "npm run watch:css" writes main.css again without the hashes; the URLs
// still work in development.
function vendorFonts() {
    const cssPath = path.resolve(__dirname, 'css/main.css');
    if (!fs.existsSync(cssPath)) {
        console.warn('⚠️ Warning: css/main.css not found. Run "npm run build:css" first.');
        return;
    }
    const packages = ['@fontsource', '@fontsource-variable']
        .map(scope => path.resolve(__dirname, 'node_modules', scope))
        .filter(dir => fs.existsSync(dir))
        .flatMap(dir => fs.readdirSync(dir).map(name => path.join(dir, name)));
    const filesDir = path.resolve(__dirname, 'css/files');
    let missing = false;

    const css = fs.readFileSync(cssPath, 'utf8').replace(
        /url\((['"]?)\.\/files\/([\w.-]+\.woff2?)(\?v=[0-9a-f]*)?\1\)/g,
        (match, quote, file) => {
            const pkg = packages.find(dir => fs.existsSync(path.join(dir, 'files', file)));
            if (!pkg) {
                console.error(`❌ css/main.css loads ./files/${file}, but no Fontsource package has it`);
                missing = true;
                return match;
            }
            fs.mkdirSync(filesDir, { recursive: true });
            const dest = path.join(filesDir, file);
            fs.copyFileSync(path.join(pkg, 'files', file), dest);
            const licence = path.join(pkg, 'LICENSE');
            if (fs.existsSync(licence)) {
                fs.copyFileSync(licence, path.join(filesDir, `${path.basename(pkg)}-LICENSE.txt`));
            }
            const hash = crypto.createHash('sha256').update(fs.readFileSync(dest)).digest('hex');
            console.log(`✓ Copied the font ${file} -> css/files/`);
            return `url(./files/${file}?v=${hash.slice(0, 12)})`;
        }
    );
    if (missing && isProduction) {
        process.exit(1);
    }
    fs.writeFileSync(cssPath, css);
}

vendorFonts();

console.log('✨ All assets copied successfully!');

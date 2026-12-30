/* Stores the answers of the form on /cloud. It runs for /api/cloud-interest
   and gives each other request back to the static files. */

const PATH = '/api/cloud-interest';
const MAX_BODY = 4096; // bytes
const MAX_EMAIL = 254;
const MAX_TEXT = 500; // the maxlength in cloud.html
const ANSWERS = ['yes', 'maybe', 'no'];
const PARTS = ['address', 'emails', 'passwords', 'status', 'backup'];
const GUESTS = ['1-5', '6-15', '16+'];
const ACCESS = ['proxy', 'vpn', 'plex', 'home', 'other'];
const SOURCES = ['setup', 'whats-new', 'site'];

/* _headers does not apply to a script. These are the headers of its rule for
   all pages: a test compares them. */
const HEADERS = {
  'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'strict-origin-when-cross-origin',
  'Cache-Control': 'no-store',
};

const THANKS = { status: 200, text: 'Thank you! Your answer is saved.' };
const THANKS_NO = { status: 200, text: 'Thank you! A no helps just as much.' };
const WRONG_EMAIL = { status: 400, text: 'Please enter a valid email address.', field: 'email' };
const NO_ANSWER = { status: 400, text: 'Please choose Yes, Maybe or No.' };
const NOT_VALID = { status: 400, text: 'Your answer isn’t saved. Please reload the page and try again.' };
const TOO_LONG = { status: 413, text: 'Your answer is too long. Please make it shorter.' };
const TOO_MANY = { status: 429, text: 'Too many answers at once. Please wait a minute and try again.' };
const FAILED = { status: 503, text: 'Your answer isn’t saved. Please try again later.' };
const useTheForm = (status) => ({ status, text: 'Please use the form on wizarr.dev/cloud.' });

export default {
  async fetch(request, env) {
    if (new URL(request.url).pathname !== PATH) return env.ASSETS.fetch(request);
    let result;
    try {
      result = await receive(request, env);
    } catch {
      /* No detail: a log must not have data of a visitor. */
      console.error('cloud-interest: the answer was not saved');
      result = FAILED;
    }
    return respond(request, result);
  },
};

async function receive(request, env) {
  if (request.method !== 'POST') return useTheForm(405);
  if (request.headers.get('Origin') !== new URL(request.url).origin) return useTheForm(403);
  const type = (request.headers.get('Content-Type') || '').split(';')[0].trim().toLowerCase();
  if (type !== 'application/x-www-form-urlencoded') return useTheForm(415);

  /* The IP address is only the key of the limit. It is not stored. */
  const { success } = await env.LIMIT.limit({ key: request.headers.get('CF-Connecting-IP') || '' });
  if (!success) return TOO_MANY;

  const body = await readBody(request);
  if (body === null) return TOO_LONG;
  const form = new URLSearchParams(body);
  if (form.get('website')) return NOT_VALID; // the trap field

  const answer = form.get('answer');
  if (!answer) return NO_ANSWER;
  if (!ANSWERS.includes(answer)) return NOT_VALID;

  const row = { answer, email: null, parts: null, guests: null, access: null, message: null };
  if (answer === 'no') {
    row.message = clean(form.get('why'));
  } else {
    row.email = clean(form.get('email'))?.toLowerCase();
    if (!row.email || row.email.length > MAX_EMAIL || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(row.email)) return WRONG_EMAIL;
    const parts = form.getAll('parts');
    if (!parts.every((part) => PARTS.includes(part))) return NOT_VALID;
    row.parts = PARTS.filter((part) => parts.includes(part)).join(',') || null;
    row.guests = form.get('guests') || null;
    if (row.guests && !GUESTS.includes(row.guests)) return NOT_VALID;
    row.access = form.get('access') || null;
    if (row.access && !ACCESS.includes(row.access)) return NOT_VALID;
    row.message = clean(form.get('missing'));
  }
  if (row.message?.length > MAX_TEXT) return TOO_LONG;

  await save(env.DB, row, source(request));
  return answer === 'no' ? THANKS_NO : THANKS;
}

/* The email is unique, so a second answer replaces the first one. An answer
   without an email (NULL) is always a new row. */
async function save(db, row, from) {
  await db.prepare(
    `CREATE TABLE IF NOT EXISTS answers (
      created TEXT NOT NULL, answer TEXT NOT NULL, email TEXT UNIQUE, parts TEXT,
      guests TEXT, access TEXT, message TEXT, source TEXT NOT NULL
    )`,
  ).run();
  await db.prepare(
    `INSERT OR REPLACE INTO answers (created, answer, email, parts, guests, access, message, source)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
  ).bind(new Date().toISOString(), row.answer, row.email, row.parts, row.guests, row.access, row.message, from).run();
}

/* The form is on this site, so the browser sends its full address, with
   ?from=, as the referrer. */
function source(request) {
  const referrer = request.headers.get('Referer');
  const from = URL.canParse(referrer) ? new URL(referrer).searchParams.get('from') : null;
  return SOURCES.includes(from) ? from : 'other';
}

/* Without the control characters, which can change a terminal that shows the
   answers. A line break stays. */
function clean(text) {
  return (text || '').replace(/\r\n?/g, '\n').replace(/[^\P{Cc}\n]/gu, '').trim() || null;
}

/* The text of the body, or null when it is too long. */
async function readBody(request) {
  const decoder = new TextDecoder();
  let size = 0, text = '';
  for await (const chunk of request.body || []) {
    size += chunk.byteLength;
    if (size > MAX_BODY) return null;
    text += decoder.decode(chunk, { stream: true });
  }
  return text + decoder.decode();
}

/* JSON for cloud.js, a page for a form that was sent without JavaScript. */
function respond(request, { status, text, field }) {
  const headers = status === 405 ? { ...HEADERS, Allow: 'POST' } : HEADERS;
  if ((request.headers.get('Accept') || '').includes('application/json')) return Response.json({ text, field }, { status, headers });
  return new Response(page(status, text), { status, headers: { ...headers, 'Content-Type': 'text/html; charset=utf-8' } });
}

function page(status, text) {
  const saved = status === 200;
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${text}</title>
<meta name="robots" content="noindex">
<meta name="color-scheme" content="light dark">
<meta name="theme-color" media="(prefers-color-scheme: light)" content="#f1f3f6">
<meta name="theme-color" media="(prefers-color-scheme: dark)" content="#0a0c10">
<link rel="icon" href="/favicon.ico" sizes="any">
<link rel="stylesheet" href="/assets/site.css">
<script src="/assets/theme.js"></script>
</head>
<body>
<main class="lost">
  <a class="brand" href="/"><img src="/assets/media/wizarr.9bd2e473.webp" alt="" width="34" height="34">Wizarr</a>
  <h1>${text}</h1>
  ${saved ? '' : '<p>To change your answer, use the back button of your browser.</p>'}
  <div class="actions">
    ${saved ? '<a class="btn primary" href="/">Go to the home page</a>' : '<a class="btn primary" href="/cloud">Go to the form</a>'}
  </div>
</main>
</body>
</html>
`;
}

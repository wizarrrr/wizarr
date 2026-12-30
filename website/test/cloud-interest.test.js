/* The form on /cloud, with the real configuration and a local D1 database.
   Run "npm test" in website/. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, afterEach, before, test } from 'node:test';
import { createTestHarness } from 'wrangler';

const PATH = '/api/cloud-interest';
const server = createTestHarness({ workers: [{ configPath: './wrangler.jsonc' }] });
let origin, visitor = 0;

before(async () => { origin = (await server.listen()).url.origin; });
after(() => server.close());
afterEach(async () => { await (await database()).exec('DROP TABLE IF EXISTS answers'); });

const database = async () => (await server.getWorker().getEnv()).DB;
const rows = async () => (await (await database()).prepare('SELECT * FROM answers ORDER BY rowid').all()).results;
const noRows = async () => assert.equal((await (await database()).prepare("SELECT name FROM sqlite_master WHERE name = 'answers'").all()).results.length, 0);

/* Each request comes from a new visitor, so the limit does not count it. */
function send(fields, headers = {}, from = '?from=site') {
  return server.fetch(PATH, {
    method: 'POST',
    headers: {
      Origin: origin, Referer: `${origin}/cloud${from}`, Accept: 'application/json',
      'Content-Type': 'application/x-www-form-urlencoded', 'CF-Connecting-IP': `192.0.2.${++visitor}`, ...headers,
    },
    body: typeof fields === 'string' ? fields : new URLSearchParams(fields).toString(),
  });
}
async function refused(status, ...requests) {
  for (const response of await Promise.all(requests)) {
    assert.equal(response.status, status);
    assert.doesNotMatch((await response.json()).text, /thank/i);
  }
  await noRows();
}

test('Yes stores all fields', async () => {
  const response = await send('answer=yes&email=maya%40example.com&parts=backup&parts=address&guests=16%2B&access=vpn&missing=+More+%0D%0Alines+&why=not+this', {}, '?from=setup');
  assert.equal(response.status, 200);
  assert.equal((await response.json()).text, 'Thank you! Your answer is saved.');
  const [{ created, ...row }, ...rest] = await rows();
  assert.ok(Math.abs(Date.now() - Date.parse(created)) < 60_000);
  assert.deepEqual(row, { answer: 'yes', email: 'maya@example.com', parts: 'address,backup', guests: '16+', access: 'vpn', message: 'More \nlines', source: 'setup' });
  assert.equal(rest.length, 0);
});

test('Maybe needs only the email', async () => {
  assert.equal((await send({ answer: 'maybe', email: 'maya@example.com' }, {}, '?from=whats-new')).status, 200);
  const [{ created, ...row }] = await rows();
  assert.deepEqual(row, { answer: 'maybe', email: 'maya@example.com', parts: null, guests: null, access: null, message: null, source: 'whats-new' });
});

test('No is one row for each answer, and does not keep an email', async () => {
  for (const why of ['Too expensive', '']) {
    const response = await send({ answer: 'no', why, email: 'maya@example.com', parts: 'backup' });
    assert.equal((await response.json()).text, 'Thank you! A no helps just as much.');
  }
  assert.deepEqual((await rows()).map((row) => [row.answer, row.email, row.parts, row.message]), [['no', null, null, 'Too expensive'], ['no', null, null, null]]);
});

test('the same email replaces the first answer, and the visitor sees no difference', async () => {
  const first = await send({ answer: 'yes', email: 'maya@example.com', guests: '1-5', missing: 'first' });
  const second = await send({ answer: 'maybe', email: '  Maya@Example.COM ' });
  assert.deepEqual([second.status, await second.text()], [first.status, await first.text()]);
  const all = await rows();
  assert.equal(all.length, 1);
  assert.deepEqual([all[0].answer, all[0].email, all[0].guests, all[0].message], ['maybe', 'maya@example.com', null, null]);
});

test('a missing or wrong email is refused', async () => {
  const emails = ['', '   ', 'maya', 'maya@example', 'a b@example.com', 'a@b@example.com', `${'a'.repeat(250)}@example.com`];
  await Promise.all(emails.map(async (email) => {
    const response = await send({ answer: 'yes', email });
    assert.equal(response.status, 400, email);
    assert.equal((await response.json()).field, 'email');
  }));
  await noRows();
});

test('a missing answer and unknown values are refused', async () => {
  const email = 'maya@example.com';
  await refused(400, ...[{}, { answer: 'sure' }, { answer: 'yes', email, parts: 'x' }, { answer: 'yes', email, guests: '7' }, { answer: 'yes', email, access: 'x' }].map((fields) => send(fields)));
});

test('a long text and a long body are refused', async () => {
  await refused(413, ...[{ why: 'a'.repeat(501) }, { why: 'a'.repeat(4096) }, { other: 'a'.repeat(4096) }].map((fields) => send({ answer: 'no', ...fields })));
  assert.equal((await send({ answer: 'no', why: 'é'.repeat(500) })).status, 200);
});

test('the trap field is refused', async () => {
  await refused(400, send({ answer: 'yes', email: 'maya@example.com', website: 'https://example.com' }));
});

test('a foreign or missing Origin and another content type are refused', async () => {
  await refused(403, ...['https://example.com', 'null', ''].map((Origin) => send({ answer: 'no' }, { Origin })));
  await refused(415, send('{"answer":"no"}', { 'Content-Type': 'application/json' }), send('answer=no', { 'Content-Type': 'text/plain' }));
});

test('SQL and control characters in the text are only text', async () => {
  const text = `'); DROP TABLE answers; -- " ? ;`;
  await send({ answer: 'yes', email: "o'brien;--@example.com", missing: `${text}\u001b[2J\u0000` });
  await send({ answer: 'no', why: text });
  assert.deepEqual((await rows()).map((row) => [row.email, row.message]), [["o'brien;--@example.com", `${text}[2J`], [null, text]]);
});

test('an unknown or missing source is "other"', async () => {
  for (const from of ['?from=site', '?from=reddit', '', '?from=']) await send({ answer: 'no' }, {}, from);
  await send({ answer: 'no' }, { Referer: '' });
  assert.deepEqual((await rows()).map((row) => row.source), ['site', 'other', 'other', 'other', 'other']);
});

test('a database error is not a thank-you, and the log has no data of the visitor', async () => {
  await (await database()).exec('CREATE TABLE answers (wrong TEXT)');
  server.clearLogs();
  const response = await send({ answer: 'yes', email: 'maya@example.com' }, { 'CF-Connecting-IP': '192.0.2.200', 'User-Agent': 'TestBrowser' });
  assert.equal(response.status, 503);
  assert.match((await response.json()).text, /isn’t saved\. Please try again later\./);
  assert.doesNotMatch(JSON.stringify(server.getLogs()), /maya|192\.0\.2|TestBrowser/);
});

test('more than 10 answers in a minute from one address are refused', async () => {
  const responses = await Promise.all(Array.from({ length: 11 }, () => send({ answer: 'no' }, { 'CF-Connecting-IP': '192.0.2.201' })));
  assert.deepEqual(responses.map((response) => response.status).sort(), [...Array(10).fill(200), 429]);
  assert.equal((await rows()).length, 10);
});

test('other methods are refused', async () => {
  await Promise.all(['GET', 'HEAD', 'PUT', 'DELETE'].map(async (method) => {
    const response = await server.fetch(PATH, { method });
    assert.equal(response.status, 405, method);
    assert.equal(response.headers.get('Allow'), 'POST');
  }));
  await noRows();
});

test('without JavaScript, the answer is a page', async () => {
  const headers = { Accept: 'text/html,*/*;q=0.8', 'Sec-Fetch-Mode': 'navigate' };
  const saved = await send({ answer: 'no' }, headers);
  assert.equal(saved.headers.get('Content-Type'), 'text/html; charset=utf-8');
  assert.match(await saved.text(), /<h1>Thank you! A no helps just as much\.<\/h1>/);
  const wrong = await send({ answer: 'yes' }, headers);
  assert.equal(wrong.status, 400);
  assert.match(await wrong.text(), /<h1>Please enter a valid email address\.<\/h1>/);
});

test('only /cloud can send a form, and the script has the headers of the other pages', async () => {
  const names = ['content-security-policy', 'x-content-type-options', 'referrer-policy'];
  const headers = async (response) => names.map((name) => response.headers.get(name));
  const home = await headers(await server.fetch('/'));
  assert.match(home[0], /form-action 'none'/);
  const missing = await server.fetch('/not-a-page');
  assert.equal(missing.status, 404);
  assert.match(await missing.text(), /This link goes nowhere/);
  assert.deepEqual(await headers(missing), home);
  for (const response of [await send({ answer: 'no' }), await send({}), await server.fetch(PATH)]) assert.deepEqual(await headers(response), home);
  const cloud = await headers(await server.fetch('/cloud'));
  assert.deepEqual(cloud, [home[0].replace("form-action 'none'", "form-action 'self'"), home[1], home[2]]);
});

test('the page has a real contact address', () => {
  const page = readFileSync(new URL('../public/cloud.html', import.meta.url), 'utf8');
  assert.ok(!page.includes('CONTACT_ADDRESS'), 'Replace CONTACT_ADDRESS in public/cloud.html before the merge.');
});

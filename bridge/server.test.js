// Run with:  npm test     (uses a pretend Supabase, so nothing real is changed)
const { test, before, after } = require('node:test');
const assert = require('node:assert');
const http = require('node:http');
const { clean, parseTopic, createSaver, createApp } = require('./server.js');

const KEY = '11111111-1111-1111-1111-111111111111';
const reading = {
  p_serial: 'T-1', p_api_key: KEY, p_timestamp: '2026-12-01T10:00:00.123Z',
  p_voltage: 230, p_current: 5, p_power: 1100, p_energy_kwh: 0.0015, p_power_factor: 0.95,
};
let fake, url, next, last;

before(async () => {
  fake = http.createServer((req, res) => {
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => {
      last = { path: req.url, body: JSON.parse(body) };
      res.writeHead(next.status, { 'Content-Type': 'application/json' });
      res.end(next.body);
    });
  });
  await new Promise((r) => fake.listen(0, '127.0.0.1', r));
  url = `http://127.0.0.1:${fake.address().port}`;
});
after(() => { fake.closeAllConnections(); fake.close(); });

test('topics: only correct ones are accepted', () => {
  assert.deepEqual(parseTopic('energyiq/v1/0123456789abcdef/alert/42'),
    { meterId: '0123456789abcdef', kind: 'alert', number: '42' });
  for (const bad of ['energyiq/v1/0123456789abcdef/ack', 'energyiq/v1/x/alert/1',
    'energyiq/v1/0123456789abcdef/other/1', 'energyiq/v1/0123456789abcdef/alert/x']) {
    assert.equal(parseTopic(bad), null);
  }
});

test('messages: extra fields are removed, bad ones are refused', () => {
  assert.deepEqual(clean('reading', { ...reading, extra: 1 }), reading);
  for (const bad of [null, 'text', [], {}, { ...reading, p_voltage: '230' }, { ...reading, p_api_key: 'x' },
    { ...reading, p_timestamp: 'yesterday' }, { ...reading, p_serial: '' }, { ...reading, p_serial: 'x'.repeat(51) }]) {
    assert.equal(clean('reading', bad), null);
  }
  assert.equal(clean('toString', reading), null);
});

test('saver: passes on Supabase answers and never logs the API key', async () => {
  const lines = [];
  const save = createSaver({ supabaseUrl: url, supabaseKey: 'k', log: (l) => lines.push(l) });
  next = { status: 200, body: '1001' };
  assert.deepEqual(await save('reading', reading), { status: 200, text: '1001' });
  assert.equal(last.path, '/rest/v1/rpc/ingest_device_reading');
  assert.deepEqual(last.body, reading);
  next = { status: 200, body: '"210.0,250.0,20.0"' };
  assert.deepEqual(await save('limits', { p_serial: 'T-1', p_api_key: KEY }), { status: 200, text: '210.0,250.0,20.0' });
  next = { status: 403, body: '{"code":"28000","message":"wrong\\nkey"}' };
  assert.deepEqual(await save('reading', reading), { status: 403, text: 'wrong key' });
  next = { status: 404, body: '{}' };
  assert.equal((await save('reading', reading)).status, 404);
  assert.ok(!lines.join('\n').includes(KEY));
  assert.ok(lines.at(-1).includes('003_cat_b.sql'));
});

test('saver: Supabase down = 503, so the meter tries again', async () => {
  const save = createSaver({ supabaseUrl: 'http://127.0.0.1:1', supabaseKey: 'k', log: () => {} });
  assert.equal((await save('reading', reading)).status, 503);
});

test('REST API', async () => {
  const save = createSaver({ supabaseUrl: url, supabaseKey: 'k', log: () => {} });
  const server = createApp({ save, isConnected: () => true }).listen(0, '127.0.0.1');
  await new Promise((r) => server.once('listening', r));
  const base = `http://127.0.0.1:${server.address().port}`;
  const post = (path, body) => fetch(base + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body });
  try {
    assert.deepEqual(await (await fetch(`${base}/health`)).json(), { ok: true, mqtt: 'connected' });
    next = { status: 200, body: '5' };
    assert.equal((await post('/api/reading', JSON.stringify(reading))).status, 200);
    assert.equal((await post('/api/reading', '{}')).status, 400);
    assert.equal((await post('/api/reading', '{bad')).status, 400);
    assert.equal((await post('/api/reading', JSON.stringify({ x: 'x'.repeat(2000) }))).status, 413);
    assert.equal((await post('/api/other', '{}')).status, 404);
  } finally {
    server.closeAllConnections();
    server.close();
  }
});

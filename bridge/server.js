// EnergyIQ backend API (Node.js / Express) - CAT B M3F4, M4F1, M4F2
//
//   ESP32 --MQTT over TLS--> broker --> this program --HTTPS--> Supabase --> app
//
// The ESP32 publishes to   energyiq/v1/<meterId>/<kind>/<number>
//   kind = reading | alert | limits       payload = JSON
// After Supabase answers, we publish to  energyiq/v1/<meterId>/ack
//   "<number> <status> <answer>"   for example "42 200 1001"
// The ESP32 keeps every message until it gets this answer, so nothing is lost
// when this program, the broker or Supabase is down for a short time.
//
// The same data can be sent with REST (for testing in Postman, this PC only):
//   GET  /health     POST /api/reading     POST /api/alert     POST /api/limits
const crypto = require('node:crypto');
const express = require('express');
const mqtt = require('mqtt');

// Which Supabase function saves each kind of message, and its fields.
const KINDS = {
  reading: {
    rpc: 'ingest_device_reading',
    text: ['p_serial', 'p_api_key', 'p_timestamp'],
    numbers: ['p_voltage', 'p_current', 'p_power', 'p_energy_kwh', 'p_power_factor'],
  },
  alert: {
    rpc: 'ingest_device_alert',
    text: ['p_serial', 'p_api_key', 'p_timestamp', 'p_alert_type'],
    numbers: ['p_value', 'p_limit'],
  },
  limits: { rpc: 'get_device_limits', text: ['p_serial', 'p_api_key'], numbers: [] },
};
const MAX_BYTES = 1024;
const MAX_BUSY = 20; // messages being saved at the same time
const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

/** Returns only the expected fields, or null if something is missing or wrong. */
function clean(kind, data) {
  if (!Object.hasOwn(KINDS, kind) || !data || typeof data !== 'object') return null;
  const out = {};
  for (const f of KINDS[kind].text) {
    if (typeof data[f] !== 'string' || !data[f] || data[f].length > 50) return null;
    out[f] = data[f];
  }
  for (const f of KINDS[kind].numbers) {
    if (!Number.isFinite(data[f])) return null;
    out[f] = data[f];
  }
  if (!UUID.test(out.p_api_key)) return null;
  if ('p_timestamp' in out && Number.isNaN(Date.parse(out.p_timestamp))) return null;
  return out;
}

/** "energyiq/v1/<meterId>/<kind>/<number>" -> its parts, or null. */
function parseTopic(topic) {
  const m = /^energyiq\/v1\/([0-9a-f]{16})\/(reading|alert|limits)\/(\d{1,10})$/.exec(topic);
  return m && { meterId: m[1], kind: m[2], number: m[3] };
}

/** Makes the function that checks one message and saves it in Supabase. */
function createSaver({ supabaseUrl, supabaseKey, log = console.log }) {
  let busy = 0;
  return async function save(kind, data) {
    const body = clean(kind, data);
    if (!body) return { status: 400, text: 'bad message' };
    if (busy >= MAX_BUSY) return { status: 503, text: 'busy' };
    busy++;
    // JSON.stringify stops a strange serial from breaking the log. API keys are never logged.
    const name = `${kind} ${JSON.stringify(body.p_serial)}`;
    try {
      const res = await fetch(`${supabaseUrl}/rest/v1/rpc/${KINDS[kind].rpc}`, {
        method: 'POST',
        headers: { apikey: supabaseKey, 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(6000),
      });
      const raw = await res.text();
      let answer = raw;
      try {
        const json = JSON.parse(raw);
        answer = json && typeof json === 'object' ? json.message : json;
      } catch { /* not JSON: keep the text */ }
      const text = String(answer ?? '').replace(/[\r\n]+/g, ' ').slice(0, 120);
      if (res.status === 200) log(`${name} saved${kind === 'limits' ? ` (${text})` : ` at ${body.p_timestamp}`}`);
      else if (res.status === 404) log(`${name} NOT saved: run supabase/003_cat_b.sql first`);
      else log(`${name} NOT saved (${res.status}) ${text}`);
      return { status: res.status, text };
    } catch (e) {
      log(`${name} NOT saved: cannot reach Supabase (${e.name}). The meter will try again.`);
      return { status: 503, text: 'cannot reach Supabase' };
    } finally {
      busy--;
    }
  };
}

/** Connects to the MQTT broker and answers every message. */
function startMqtt({ url, username, password, save, log = console.log }) {
  const client = mqtt.connect(url, {
    username, password,
    clientId: `energyiq-bridge-${crypto.randomBytes(4).toString('hex')}`,
    rejectUnauthorized: true, // the broker must have a real certificate
    reconnectPeriod: 5000,
  });
  client.on('connect', () => {
    client.subscribe('energyiq/v1/+/+/+', { qos: 1 }, (err, granted) => {
      if (err || granted?.some((g) => g.qos >= 128)) log('MQTT: the broker did not allow us to subscribe. Check its permissions.');
      else log('MQTT: connected, waiting for meters...');
    });
  });
  client.on('close', () => log('MQTT: not connected, trying again...'));
  client.on('error', (e) => log(`MQTT error: ${e.message}`));
  client.on('message', async (topic, payload) => {
    const t = parseTopic(topic);
    if (!t) return;
    let data = null;
    if (payload.length <= MAX_BYTES) {
      try { data = JSON.parse(payload.toString('utf8')); } catch { /* handled as a bad message */ }
    }
    const r = await save(t.kind, data);
    client.publish(`energyiq/v1/${t.meterId}/ack`, `${t.number} ${r.status} ${r.text}`);
  });
  return client;
}

/** The REST API. */
function createApp({ save, isConnected }) {
  const app = express();
  app.disable('x-powered-by');
  app.use(express.json({ limit: MAX_BYTES }));
  app.get('/health', (req, res) => res.json({ ok: true, mqtt: isConnected() ? 'connected' : 'not connected' }));
  app.post('/api/:kind', async (req, res) => {
    if (!Object.hasOwn(KINDS, req.params.kind)) return res.status(404).json({ message: 'not found' });
    const r = await save(req.params.kind, req.body);
    res.status(r.status).json({ message: r.text });
  });
  app.use((err, req, res, next) => res.status(err.status ?? 500).json({ message: 'bad request' }));
  return app;
}

function main() {
  const { MQTT_HOST, MQTT_USERNAME, MQTT_PASSWORD, SUPABASE_URL, SUPABASE_KEY } = process.env;
  const missing = Object.entries({ MQTT_HOST, MQTT_USERNAME, MQTT_PASSWORD, SUPABASE_URL, SUPABASE_KEY })
    .filter(([, v]) => !v).map(([k]) => k);
  if (missing.length) {
    console.error(`Fill in these lines in the .env file: ${missing.join(', ')}`);
    process.exit(1);
  }
  if (!SUPABASE_KEY.startsWith('sb_publishable_')) {
    console.error('SUPABASE_KEY must be the publishable key (sb_publishable_...), never the secret key.');
    process.exit(1);
  }
  const save = createSaver({ supabaseUrl: SUPABASE_URL, supabaseKey: SUPABASE_KEY });
  const client = startMqtt({
    url: `mqtts://${MQTT_HOST}:${process.env.MQTT_PORT || 8883}`, // mqtts = always encrypted
    username: MQTT_USERNAME, password: MQTT_PASSWORD, save,
  });
  const port = Number(process.env.API_PORT || 3000);
  const server = createApp({ save, isConnected: () => client.connected })
    .listen(port, '127.0.0.1', (err) => { // this PC only
      if (err) console.error(`REST API did not start (port ${port}): ${err.message}. Change API_PORT in .env. MQTT still works.`);
      else console.log(`REST API: http://127.0.0.1:${port}/health`);
    });
  process.on('SIGINT', () => { server.close(); client.end(true, () => process.exit(0)); });
}

if (require.main === module) main();
module.exports = { clean, parseTopic, createSaver, startMqtt, createApp };

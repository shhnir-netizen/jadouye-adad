const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { randomUUID } = require('node:crypto');
const profile = { id: randomUUID(), full_name: 'Test', school: 'Test', class_name: 'Test', teacher: 'Test' };
const storage = new Map([['jadouye_profile_v1', JSON.stringify(profile)]]);
const elements = new Map(), handlers = {}, requests = [];
let online = false;
const context = {
  window: { JADOOYE_SUPABASE_URL: 'https://example.supabase.co', JADOOYE_SUPABASE_ANON_KEY: 'public', addEventListener: (name, cb) => { handlers[name] = cb; } },
  localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) },
  crypto: { randomUUID }, navigator: { userAgent: '', language: 'en' }, screen: { width: 100, height: 100 },
  document: { getElementById: id => { if (!elements.has(id)) elements.set(id, { textContent: '', addEventListener() {} }); return elements.get(id); }, visibilityState: 'visible' },
  setInterval() {}, clearInterval() {}, console: { warn() {} },
  fetch: async (_url, options) => {
    requests.push(JSON.parse(options.body));
    if (!online) throw new Error('offline');
    return { ok: true, json: async () => ({ ok: true }) };
  },
};
context.globalThis = context;
const wait = () => new Promise(resolve => setTimeout(resolve, 15));
(async () => {
  vm.runInNewContext(fs.readFileSync('source/app-tracking.js', 'utf8'), context);
  await wait();
  const queueKey = 'jad_event_queue_v1_' + profile.id;
  const queued = JSON.parse(storage.get(queueKey));
  assert.equal(queued.length, 1);
  const originalId = queued[0].client_event_id;
  online = true;
  handlers.online();
  await wait();
  const sent = requests.filter(request => request.action === 'event');
  assert.equal(sent.length, 1);
  assert.equal(sent[0].event.client_event_id, originalId);
  assert.deepEqual(JSON.parse(storage.get(queueKey)), []);
  console.log('Offline retry test passed');
})().catch(error => { console.error(error); process.exitCode = 1; });

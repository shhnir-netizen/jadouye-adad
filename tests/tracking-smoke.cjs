const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { randomUUID } = require('node:crypto');

async function run(profileSucceeds) {
  const requests = [];
  const storage = new Map([
    ['jadouye_profile_v1', JSON.stringify({ id: randomUUID(), full_name: 'Test', school: 'Test', class_name: 'Test', teacher: 'Test' })],
  ]);
  const profileId = JSON.parse(storage.get('jadouye_profile_v1')).id;
  storage.set('jad_profile_uploaded_' + profileId, '1');
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, { hidden: false, textContent: '', addEventListener() {} });
    return elements.get(id);
  };
  const context = {
    window: { JADOOYE_SUPABASE_URL: 'https://example.supabase.co', JADOOYE_SUPABASE_ANON_KEY: 'public', addEventListener() {} },
    localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) },
    crypto: { randomUUID }, navigator: { userAgent: '', language: 'en' }, screen: { width: 100, height: 100 },
    document: { getElementById: element, visibilityState: 'visible' },
    setInterval() {}, clearInterval() {}, console: { warn() {} },
    fetch: async (_url, options) => {
      const request = JSON.parse(options.body);
      requests.push(request);
      const ok = request.action !== 'profile' || profileSucceeds;
      return { ok, status: ok ? 200 : 500, json: async () => ok ? { ok: true } : { error: 'test_error' } };
    },
  };
  context.globalThis = context;
  vm.runInNewContext(fs.readFileSync('source/app-tracking.js', 'utf8'), context);
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(requests[0].action, 'profile', 'stale local marker must not skip profile registration');
  if (profileSucceeds) {
    assert.equal(requests[1].action, 'event');
    assert.match(requests[1].event.client_event_id, /^[0-9a-f-]{36}$/);
    assert.equal(requests[1].event.student_id, profileId);
  } else {
    assert.equal(requests.filter(r => r.action === 'event').length, 0, 'failed profile must not send session events');
    assert.equal(JSON.parse(storage.get('jad_event_queue_v1_' + profileId)).length, 1, 'failed event remains queued');
    assert.equal(storage.has('jad_profile_uploaded_' + profileId), false);
  }
}
(async () => {
  await run(true);
  await run(false);
  console.log('Tracking smoke tests passed');
})().catch(error => { console.error(error); process.exitCode = 1; });

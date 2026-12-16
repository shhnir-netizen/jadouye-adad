// First compile: npx --yes esbuild supabase/functions/jad-api/index.ts --platform=neutral --format=esm --outfile=/tmp/jad-edge-test.mjs
import assert from 'node:assert/strict';
import { webcrypto, randomUUID } from 'node:crypto';

if (!globalThis.crypto) Object.defineProperty(globalThis, 'crypto', { value: webcrypto });
const env = { ALLOWED_ORIGINS: 'https://example.test', SUPABASE_URL: 'https://db.test', SUPABASE_SERVICE_ROLE_KEY: 'test-service-key', SUPABASE_ANON_KEY: 'test-public-key', RATE_LIMIT_HMAC_SECRET: 'x'.repeat(64) };
let handler, allowed = true, inserts = 0;
globalThis.Deno = { env: { get: name => env[name] }, serve: fn => { handler = fn; } };
globalThis.fetch = async (url) => {
  if (url.endsWith('/rpc/jad_take_rate_limit')) return new Response(JSON.stringify(allowed));
  inserts++;
  return new Response(null, { status: 204 });
};
await import('file:///tmp/jad-edge-test.mjs');
function request(body, origin = 'https://example.test', method = 'POST') {
  return handler(new Request('https://edge.test', { method, headers: { origin, apikey: 'test-public-key', 'cf-connecting-ip': '192.0.2.1' }, ...(method === 'POST' ? { body: JSON.stringify(body) } : {}) }));
}
const preflight = await request(null, 'https://example.test', 'OPTIONS');
assert.equal(preflight.status, 204);
assert.equal(preflight.headers.get('access-control-allow-origin'), 'https://example.test');
assert.equal((await request({}, 'https://other.test')).status, 403);
const badProfile = await request({ action: 'profile', profile: { id: randomUUID(), full_name: 'A', school: 'X', class_name: 'X', teacher: 'X' } });
assert.equal(badProfile.status, 400);
const event = { client_event_id: randomUUID(), student_id: randomUUID(), session_id: randomUUID(), event_type: 'session_start', occurred_at: new Date(Date.now() - 2 * 86400000).toISOString(), details: {} };
assert.equal((await request({ action: 'event', event })).status, 200);
assert.equal(inserts, 1);
event.occurred_at = new Date(Date.now() - 31 * 86400000).toISOString();
assert.equal((await request({ action: 'event', event })).status, 400);
assert.equal(inserts, 1);
allowed = false;
assert.equal((await request({})).status, 429);
console.log('Edge handler local tests passed');

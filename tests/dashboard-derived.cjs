const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const html = fs.readFileSync('source/admin.html', 'utf8');
const start = html.indexOf('function makeDerived()');
const end = html.indexOf('\nfunction render()', start);
assert.ok(start >= 0 && end > start);
const context = { students: [{ id: 'student' }], events: [], sessionRows: [], gameRows: [], wrongRows: [], Date, Map, Math };
vm.createContext(context);
vm.runInContext(html.slice(start, end), context);
function event(type, second, game = 'game') {
  return { student_id: 'student', session_id: 'session', game_id: game, event_type: type, occurred_at: `2026-01-01T00:00:${String(second).padStart(2, '0')}Z` };
}
context.events = [event('game_start', 0), event('heartbeat', 10), event('session_end', 20)];
context.makeDerived();
assert.equal(context.gameRows[0].exact, false, 'session end is not a recorded game end');
assert.equal(context.sessionRows[0].exact, true);
context.events = [event('game_start', 0), event('wrong_answer', 10)];
context.makeDerived();
assert.equal(context.sessionRows[0].endSource, 'event');
assert.equal(context.sessionRows[0].exact, false);
context.events = [event('game_start', 0), event('heartbeat', 10)];
context.makeDerived();
assert.equal(context.sessionRows[0].endSource, 'heartbeat');
context.events.push(event('game_end', 20));
context.makeDerived();
assert.equal(context.gameRows[0].exact, true);
console.log('Dashboard derivation tests passed');

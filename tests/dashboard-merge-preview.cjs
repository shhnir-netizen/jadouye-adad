const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const html = fs.readFileSync('source/admin.html', 'utf8');
const start = html.indexOf("$('merge-confirm').onclick=");
const end = html.indexOf("\n$('export-xlsx').onclick=", start);
assert.ok(start >= 0 && end > start);
const elements = { 'merge-confirm': {}, 'merge-primary': { value: 'keep' }, 'merge-panel': {}, status: {} };
let confirmation, accepted = false, calls = [];
const ctx = {
  $: id => elements[id],
  students: [
    { id: 'keep', full_name: 'Test Primary', school: 'Test School', class_name: 'A' },
    { id: 'duplicate', full_name: 'Test Duplicate', school: 'Test School', class_name: 'B' },
  ],
  events: [{ student_id: 'duplicate' }, { student_id: 'duplicate' }, { student_id: 'keep' }],
  chosen: ['keep', 'duplicate'], fmtNum: String,
  confirm: text => { confirmation = text; return accepted; },
  sb: { rpc: async (name, args) => { calls.push({ name, args }); return { error: null }; } },
  refresh: async () => {},
};
vm.createContext(ctx);
vm.runInContext(html.slice(start, end), ctx);
(async () => {
  await elements['merge-confirm'].onclick();
  assert.equal(calls.length, 0, 'cancel must not call the database');
  assert.match(confirmation, /Test Primary/);
  assert.match(confirmation, /Test Duplicate/);
  assert.match(confirmation, /2/);
  assert.match(confirmation, /ممکن است تغییر کرده باشد/);
  accepted = true;
  await elements['merge-confirm'].onclick();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, 'jad_merge_students');
  assert.equal(calls[0].args.p_keep_student_id, 'keep');
  assert.equal(calls[0].args.p_duplicate_student_id, 'duplicate');
  console.log('Merge preview and cancellation tests passed');
})().catch(error => { console.error(error); process.exitCode = 1; });

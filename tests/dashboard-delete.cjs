const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const html = fs.readFileSync('source/admin.html', 'utf8');
const start = html.indexOf('// Delete only');
const end = html.indexOf("$('export-xlsx').onclick=", start);
assert.ok(start >= 0 && end > start);
const elements = { status: {}, 'delete-selected': {}, 'delete-all': {} };
let selected = [], calls = [], accepted = false, message = '', refreshes = 0, fail = false;
const students = Array.from({length: 53}, (_, i) => ({ id: String(i), full_name: `Test ${i}`, school: 'School', class_name: 'Class' }));
const ctx = {
  students, events: [{ student_id: '1' }, { student_id: '1' }, { student_id: '3' }], deleting: false, chosen: [],
  document: { querySelectorAll: () => selected.map(value => ({value})) },
  $: id => elements[id], fmtNum: String, Set,
  confirm: text => { message = text; return accepted; },
  sb: { from: table => { assert.equal(table,'students'); return { delete: () => ({ in: (key, ids) => {
    assert.equal(key,'id'); assert.ok(ids.length); calls.push([...ids]);
    return { select: async field => { assert.equal(field,'id'); return fail ? {error:{code:'23503',message:'foreign key'}} : {data:ids.map(id=>({id})),error:null}; } };
  } }) }; } },
  refresh: async () => { refreshes++; }, renderMergeControls() {},
};
vm.createContext(ctx);vm.runInContext(html.slice(start,end),ctx);
(async () => {
  selected=['1','3','4'];
  await elements['delete-selected'].onclick();
  assert.equal(calls.length,0,'cancel must not delete');
  assert.match(message,/Test 1/); assert.match(message,/Test 3/); assert.match(message,/3 رویداد/); assert.match(message,/برگشت‌ناپذیر/);
  accepted=true;await elements['delete-selected'].onclick();
  assert.deepEqual(calls,[['1','3','4']]);assert.match(elements.status.textContent,/3 نفر/);
  calls=[];await elements['delete-all'].onclick();
  assert.deepEqual(calls.map(c=>c.length),[50,3]);assert.match(message,/حتی موارد پنهان‌شده/);assert.match(elements.status.textContent,/53 نفر/);
  calls=[];selected=['1'];fail=true;await elements['delete-selected'].onclick();
  assert.equal(calls.length,1);assert.match(elements.status.textContent,/ادغام‌شده/);assert.match(elements.status.textContent,/نامشخص/);
  assert.equal(refreshes,3);console.log('Dashboard delete preview, cancellation, selection, batching and failure tests passed');
})().catch(e=>{console.error(e);process.exitCode=1});

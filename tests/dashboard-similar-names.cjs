const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const html = fs.readFileSync('source/admin.html', 'utf8');
const start = html.indexOf('function normalizePersonName('), end = html.indexOf('function render(){', start);
assert.ok(start >= 0 && end > start);
const ctx = {}; vm.createContext(ctx); vm.runInContext(html.slice(start, end), ctx);
const people = [
  { id: 'a', full_name: 'علی رضایی' },
  { id: 'b', full_name: 'علي رضايی' },
  { id: 'c', full_name: 'محمد کریمی' },
  { id: 'd', full_name: 'محمد كريمى' },
  { id: 'e', full_name: 'محمود کریمی' },
  { id: 'f', full_name: 'سارا احمدی' },
  { id: 'g', full_name: 'محمد کریمى' },
  { id: 'h', full_name: 'یک' },
  { id: 'i', full_name: 'یک' },
];
const ids = ctx.findSimilarNameIds(people);
for (const id of ['a','b','c','d','e','g']) assert.ok(ids.has(id), `expected flag ${id}`);
for (const id of ['f','h','i']) assert.ok(!ids.has(id), `unexpected flag ${id}`);
assert.equal(ctx.normalizePersonName('عَلـی\u200cرضايي'), ctx.normalizePersonName('علی رضایی'));
assert.equal(ctx.similarNameDistance('abcdefgh','abcxefgh',1), true);
assert.equal(ctx.similarNameDistance('abcdefgh','xyzxefgh',2), false);
assert.equal(ctx.findSimilarNameIds([{id: 1, full_name:'علی رضایی'}]).size, 0);
console.log('Similar-name normalization and matching tests passed');

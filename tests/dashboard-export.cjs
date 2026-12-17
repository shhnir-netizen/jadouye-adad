const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync('source/admin.html', 'utf8');
function section(from, to) {
  const start = html.indexOf(from), end = html.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `Missing section: ${from}`);
  return html.slice(start, end);
}
const elements = {}, messages = [];
let saved;
const XLSX = {
  utils: {
    book_new: () => ({ sheets: [] }),
    json_to_sheet: rows => ({ rows }),
    book_append_sheet: (book, sheet, name) => book.sheets.push({ name, sheet }),
  },
  writeFile: (book, filename) => { saved = { book, filename }; },
};
const mobile = { userAgent: 'Mozilla/5.0 (Linux; Android 12; Pixel 4) Chrome/123.0', mobile: true };
const desktop = { userAgent: 'Mozilla/5.0 Firefox/120.0', mobile: false };
const ctx = {
  $: id => elements[id] ||= {}, window: { XLSX }, XLSX,
  students: [{ id: 'test', full_name: 'Test', school: 'Test', class_name: 'Test', teacher: 'Test', device_info: desktop }],
  events: [{ student_id: 'test', event_type: 'session_start', details: { device: mobile } }],
  sessionRows: [{ student_id: 'test', duration: 1000, exact: true, start: '2026-01-01', end: '2026-01-01' }],
  gameRows: [], wrongRows: [], fmtNum: String, fmtDuration: () => '۰۰:۰۰:۰۱', dateOnly: x => x, timeOnly: x => x, dateTime: x => x,
  alert: msg => messages.push(msg), console: { error() {} }, Date,
};
vm.createContext(ctx);
vm.runInContext(section('function deviceLabel(info)', '\nlet sb='), ctx);
vm.runInContext(section('function makeDominantDevice()', '\nfunction render()'), ctx);
vm.runInContext(section("$('export-xlsx').onclick=", '\nfunction subscribe()'), ctx);
elements['export-xlsx'].onclick();
assert.equal(saved.book.sheets.length, 5);
assert.equal(saved.book.sheets[1].sheet.rows[0]['نام'], 'Test');
assert.match(saved.book.sheets[1].sheet.rows[0]['دستگاه'], /اندروید/);
assert.equal(saved.book.sheets[1].sheet.rows[0]['مدت کل (ساعت:دقیقه:ثانیه)'], '۰۰:۰۰:۰۱');
assert.match(saved.filename, /\.xlsx$/);
XLSX.writeFile = () => { throw new Error('test failure'); };
elements['export-xlsx'].onclick();
assert.match(messages[0], /ناموفق/);
console.log('Dashboard export tests passed');

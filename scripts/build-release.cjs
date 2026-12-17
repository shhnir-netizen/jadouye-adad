// Generate the public files from readable sources. Never edit the generated files.
const fs = require('node:fs');
const path = require('node:path');
const obfuscator = require('javascript-obfuscator');
const root = path.join(__dirname, '..');
const options = {
  compact: true, seed: 20261216, renameGlobals: false,
  controlFlowFlattening: false, deadCodeInjection: false,
  selfDefending: false, debugProtection: false, stringArray: true,
  stringArrayEncoding: [], stringArrayThreshold: 0.75,
};
function transform(code) {
  const output = obfuscator.obfuscate(code, options).getObfuscatedCode();
  if (/<\/script/i.test(output)) throw new Error('Unsafe script closing tag in generated JavaScript');
  return output;
}
function htmlFile(name, expected, skipLast) {
  const input = fs.readFileSync(path.join(root, 'source', name), 'utf8');
  let inline = 0, transformed = 0;
  const html = input.replace(/<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gi, (all, attrs, js) => {
    if (/\bsrc\s*=/i.test(attrs)) return all;
    inline++;
    // The pre-existing Cloudflare challenge snippet is third-party bootstrap code.
    if (skipLast && inline === expected) return all;
    transformed++;
    return `<script${attrs}>\n${transform(js)}\n</script>`;
  });
  if (inline !== expected || !transformed) throw new Error(`Unexpected inline script count in ${name}: ${inline}`);
  fs.writeFileSync(path.join(root, name), html);
}
htmlFile('index.html', 4, true);
htmlFile('admin.html', 1, false);
fs.writeFileSync(path.join(root, 'app-tracking.js'), transform(fs.readFileSync(path.join(root, 'source', 'app-tracking.js'), 'utf8')) + '\n');
console.log('Release files generated from readable source.');

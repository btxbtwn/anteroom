const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const EXT_ROOT = path.resolve(__dirname, '..');
const TARGET_DIRS = ['background', 'content-scripts'];

// Every console.* call in background/*.js and content-scripts/*.js must start
// with an explicit [TAG] prefix (e.g. "[EBAY]", "[POSHMARK]", or `[${TAG}]`).
const CONSOLE_CALL_RE = /\bconsole\.(log|warn|error|info|debug)\s*\((.*)/;
const STATIC_PREFIX_RE = /^['"`]\[[A-Z0-9 _-]+\]/;
const TEMPLATE_PREFIX_RE = /^`\[\$\{[^}]+\}\]/;

test('background and content-script console logs carry explicit [TAG] prefixes', () => {
  const violations = [];
  for (const dir of TARGET_DIRS) {
    const absDir = path.join(EXT_ROOT, dir);
    for (const name of fs.readdirSync(absDir).sort()) {
      if (!name.endsWith('.js')) continue;
      const fullPath = path.join(absDir, name);
      const lines = fs.readFileSync(fullPath, 'utf8').split('\n');
      lines.forEach((line, index) => {
        const trimmed = line.trim();
        if (trimmed.startsWith('//') || trimmed.startsWith('*')) return;
        const match = line.match(CONSOLE_CALL_RE);
        if (!match) return;
        const firstArg = match[2].trim();
        if (!STATIC_PREFIX_RE.test(firstArg) && !TEMPLATE_PREFIX_RE.test(firstArg)) {
          violations.push(`${dir}/${name}:${index + 1}: ${trimmed}`);
        }
      });
    }
  }
  assert.deepEqual(
    violations,
    [],
    `Extension logs must use [TAG] prefixes (e.g. [EBAY], [POSHMARK]):\n${violations.join('\n')}`,
  );
});

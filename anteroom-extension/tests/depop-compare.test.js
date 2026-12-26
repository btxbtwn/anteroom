const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

test('Depop comparison reports missing categories even when none were found', () => {
  const script = fs.readFileSync(require.resolve('../tools/form-sweep/depop/compare'), 'utf8');
  const files = {
    existsSync: () => false,
    readdirSync: () => ['depop-sweep-test.json'],
    readFileSync: () => JSON.stringify([{ dept: 'w', pt: 'tops', found: false }]),
  };
  const reader = { readForms: () => [{ fields: [{ label: 'Category', options: [] }] }] };
  let report, status;
  vm.runInNewContext(script, {
    require: name => ({ 'node:fs': files, 'node:path': require('node:path'), '../native-reader': reader })[name],
    process: { argv: ['node', 'compare.js', 'fixture'], exit: code => { status = code; } },
    console: { log: text => { report = JSON.parse(text); } },
  });
  assert.equal(status, 1);
  assert.deepEqual(report.problems, [{ key: 'w_tops', problem: 'not found on the page' }]);
});

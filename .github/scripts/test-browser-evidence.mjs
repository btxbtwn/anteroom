import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import BrowserEvidenceReporter from "./browser-evidence-reporter.mjs";
import { executionNode, rerunGuidance, verifyProjectEvidence, verifySingleVmEvidence, singleVmJob } from "./browser-project-evidence.mjs";
import { mergeShardEvidence, PROJECT_PORTS } from "./run-browser-project.mjs";
import { spawnSync } from "node:child_process";
import {
  BROWSER_REGRESSIONS,
  buildVerificationInventory,
  regressionIdentities,
  regressionKey,
  verifyCollections,
  verificationRegressions,
} from "./verify-browser-evidence.mjs";

const full = ["desktop", "phone", "phone-webkit"].map((project, index) => ({
  id: String(index).repeat(64), file: "a".repeat(64), project, expected: "passed", attempts: [],
}));
const attempt = (status, retry = 0) => ({ status, duration: 12, retry });
const actual = [
  { ...full[0], attempts: [attempt("failed"), attempt("passed", 1)] },
  { ...full[1], expected: "skipped", attempts: [attempt("skipped")] },
  { ...full[2], attempts: [attempt("passed")] },
];
const first = actual.slice(0, 2);
const second = actual.slice(2);

test("retains all three projects, retries and runtime skips", () => {
  const counts = verifyCollections(full, [first, second]);
  assert.equal(counts.desktop.retried, 1);
  assert.equal(counts.phone.skipped, 1);
  assert.deepEqual(counts["phone-webkit"].shardCounts, [0, 1]);
});

function projectEvidence() {
  const metadata = { sha: "a".repeat(40), tree: "b".repeat(40), workflowBlob: "c".repeat(40),
    run: "42", attempt: "1", npmLock: "npm", pythonLock: "python", playwright: "pw", node: executionNode,
    arch: "x64", imageOS: "ubuntu26", imageVersion: "image" };
  return ["desktop", "phone", "phone-webkit"].map((project, index) => {
    const key = Buffer.alloc(32, index + 1);
    const hash = (kind, value) => createHmac("sha256", key).update(kind + "\0" + value).digest("hex");
    // Every project lists every corrected case in its own key's namespace.
    const full = BROWSER_REGRESSIONS.map((regression) => ({
      id: hash("case", `${regression.project}/${regression.relativeFile}`),
      file: hash("file", regression.relativeFile), project: regression.project,
      spec: hash("spec", `${regression.project}\0${regression.relativeFile}\0${regression.title}`),
      expected: "passed", attempts: [],
    }));
    return { metadata: { ...metadata, project, regressions: regressionIdentities(key, project) }, full,
      cases: full.filter((row) => row.project === project).map((row) => ({ ...row, attempts: [attempt("passed")] })) };
  });
}

test("three independent private namespaces preserve exact union and verification source binding", () => {
  const records = projectEvidence();
  assert.notEqual(records[0].full[0].id, records[1].full[0].id);
  const expected = { ...records[0].metadata };
  delete expected.project;
  delete expected.regressions;
  const { full: complete, collections, counts } = verifyProjectEvidence(records, expected, "success");
  assert.equal(complete.length, BROWSER_REGRESSIONS.length);
  assert.deepEqual(counts["phone-webkit"].shardCounts, [0, 0, 3]);
  const receipt = buildVerificationInventory(complete, collections, {
    regressions: records.flatMap(({ metadata }) => metadata.regressions), target: expected.sha, tree: expected.tree,
    ciBlob: expected.workflowBlob, runId: expected.run, attempt: expected.attempt,
  });
  assert.equal(receipt.schema, 2);
  assert.equal(receipt.cases.at(-1).shard, 3);
  assert.equal(receipt.target, expected.sha);
  // Both engines: Chromium (desktop, phone) and WebKit (phone-webkit) each prove their own cases.
  assert.deepEqual(receipt.regressions.map(({ project }) => project).sort(),
    ["desktop", "phone", "phone", "phone-webkit", "phone-webkit", "phone-webkit"]);
  // A runner's metadata cannot carry another project's case, even with a matching hash.
  const tampered = projectEvidence();
  tampered[1].metadata.regressions.push(tampered[2].metadata.regressions[0]);
  tampered[2].metadata.regressions.shift();
  assert.throws(() => verifyProjectEvidence(tampered, expected, "success"), /another project/);
  // One project cannot vouch for another project's case.
  const borrowed = records.flatMap(({ metadata }) => metadata.regressions)
    .map((regression) => regression.project === "phone-webkit" ? { ...regression, project: "phone" } : regression);
  assert.throws(() => buildVerificationInventory(complete, collections, {
    regressions: borrowed, target: expected.sha, tree: expected.tree,
    ciBlob: expected.workflowBlob, runId: expected.run, attempt: expected.attempt,
  }));
});

test("aggregate runtime drift does not change the vetted execution runtime", () => {
  const records = projectEvidence();
  const expected = { ...records[0].metadata, node: "v22.23.6", imageVersion: "next-image", imageOS: "ubuntu28", arch: "arm64" };
  delete expected.project;
  delete expected.regressions;
  assert.equal(verifyProjectEvidence(records, expected, "success").full.length, BROWSER_REGRESSIONS.length);
  for (const [field, value] of [["node", "v22.23.6"], ["arch", "arm64"], ["imageOS", "ubuntu28"]]) {
    const unvetted = projectEvidence();
    for (const record of unvetted) record.metadata[field] = value;
    assert.throws(() => verifyProjectEvidence(unvetted, expected, "success"), /unvetted/);
  }
});

test("parallel project runners may record different runner image revisions", () => {
  const records = projectEvidence();
  records[1].metadata.imageVersion = "20261129.15.1";
  records[2].metadata.imageVersion = "20261214.36.1";
  const expected = { ...records[0].metadata };
  delete expected.project;
  delete expected.regressions;
  assert.equal(verifyProjectEvidence(records, expected, "success").full.length, BROWSER_REGRESSIONS.length);
  for (const bad of ["", "x".repeat(41), 7, null, undefined]) {
    const altered = projectEvidence();
    altered[1].metadata.imageVersion = bad;
    assert.throws(() => verifyProjectEvidence(altered, expected, "success"), /unvetted|mismatch/);
  }
  const missing = projectEvidence();
  delete missing[2].metadata.imageVersion;
  assert.throws(() => verifyProjectEvidence(missing, expected, "success"), /unvetted|mismatch/);
});

test("single-VM provenance rejects missing, mixed, invalid execution and altered source", () => {
  const records = projectEvidence();
  const execution = { id: "a".repeat(64), runner: "b".repeat(64), job: singleVmJob,
    python: "Python 3.12.12", browsers: { chromium: "142.0.1", webkit: "26.0" } };
  for (const r of records) r.metadata.execution = structuredClone(execution);
  const expected = { ...records[0].metadata };
  for (const field of ["project", "regressions", "execution"]) delete expected[field];
  assert.equal(verifySingleVmEvidence(records, expected, "success").full.length, BROWSER_REGRESSIONS.length);
  const mutations = [
    (r) => r.pop(),
    (r) => { delete r[0].metadata.execution; },
    (r) => { r[1].metadata.execution.id = "c".repeat(64); },
    (r) => { r[1].metadata.execution.runner = "c".repeat(64); },
    (r) => { for (const row of r) row.metadata.execution.job = "other-job"; },
    (r) => { for (const row of r) row.metadata.execution.python = "Python 3.13.1"; },
    (r) => { for (const row of r) row.metadata.execution.browsers.webkit = ""; },
  ];
  for (const key of ["sha", "tree", "workflowBlob", "run", "attempt", "npmLock", "pythonLock", "playwright", "imageVersion"]) {
    mutations.push((r) => { r[1].metadata[key] = "changed"; });
  }
  for (const mutate of mutations) {
    const altered = structuredClone(records); mutate(altered);
    assert.throws(() => verifySingleVmEvidence(altered, expected, "success"));
  }
  for (const outcome of ["failure", "cancelled", "skipped", undefined]) {
    assert.throws(() => verifySingleVmEvidence(records, expected, outcome));
  }
  assert.throws(() => verifySingleVmEvidence(projectEvidence(), expected, "success"));
});

test("CLI failures explain the same-attempt rerun requirement", () => {
  const result = spawnSync(process.execPath, [new URL("./browser-project-evidence.mjs", import.meta.url).pathname, "verify", "/missing-browser-artifacts"], { encoding: "utf8" });
  assert.equal(result.status, 1);
  assert.ok(result.stderr.includes(rerunGuidance));
});

test("matrix evidence fails closed on missing jobs, mismatched inputs and incomplete collections", () => {
  const mutations = [
    (r) => r.pop(),
    (r) => { r[1] = structuredClone(r[0]); },
    (r) => { r[2].cases = []; },
    (r) => { r[2].cases.push(r[2].cases[0]); },
    (r) => { r[2].cases[0].project = "phone"; },
    (r) => { r[2].cases[0].attempts = []; },
    (r) => { r[2].cases[0].attempts[0].status = "failed"; },
    (r) => { r[2].full.pop(); },
    (r) => { r[2].full[0].attempts = [attempt("passed")]; },
  ];
  for (const key of ["sha", "tree", "workflowBlob", "run", "attempt", "npmLock", "pythonLock", "playwright", "node", "arch", "imageOS"]) {
    mutations.push((r) => { r[2].metadata[key] = "different"; });
  }
  for (const mutate of mutations) {
    const records = projectEvidence();
    const expected = { ...records[0].metadata };
    delete expected.project;
    delete expected.regressions;
    mutate(records);
    assert.throws(() => verifyProjectEvidence(records, expected, "success"));
  }
  for (const status of ["failure", "cancelled", "skipped", "", undefined]) {
    assert.throws(() => verifyProjectEvidence(projectEvidence(), {}, status));
  }
});

test("stable gates depend on three-project execution and preserve all project diagnostics", () => {
  const text = readFileSync(new URL("../workflows/ci.yml", import.meta.url), "utf8");
  const gate = text.split("\n  studio-browser:\n")[1].split("\n  studio-code-health:")[0];
  assert.match(gate, /name: Studio browser tests \(\$\{\{ matrix.suite.name \}\}\)/);
  assert.match(gate, /needs: \[changes, studio-browser-projects, studio-browser-hosted\]/);
  assert.match(gate, /if: always\(\) && needs.changes.result == 'success'/);
  assert.match(gate, /PROJECTS_RESULT: \$\{\{ needs.studio-browser-projects.result \}\}/);
  assert.match(gate, /HOSTED_RESULT: \$\{\{ needs.studio-browser-hosted.result \}\}/);
  assert.match(gate, /test "\$HOSTED_RESULT" = success/);
  assert.match(gate, /pattern: sandbox-browser-project-\*-attempt-\$\{\{ github.run_attempt \}\}/);
  assert.doesNotMatch(gate, /^\s+(token|repository|run-id):/m);
  const matrix = text.split("\n  studio-browser-projects:\n")[1].split("\n  studio-browser-hosted:\n")[0];
  assert.match(matrix, /name: Studio browser project \(\$\{\{ matrix\.label \}\}\)/);
  const [recovery, regular] = [...matrix.matchAll(/'(\[.+?\])'/g)].map((match) => JSON.parse(match[1]));
  assert.deepEqual(recovery.map(({ label }) => label), ["desktop", "phone", "phone-webkit"]);
  assert.deepEqual(regular.map(({ project, shard_start = 1, shard_end = 4 }) => [project, shard_start, shard_end]),
    [["desktop", 1, 4], ["phone", 1, 4], ["phone-webkit", 1, 2], ["phone-webkit", 3, 4]]);
  assert.doesNotMatch(matrix, /continue-on-error:/);
  assert.ok(matrix.includes(`node-version: "${executionNode.slice(1)}"`));
  assert.match(matrix, /timeout-minutes: 40/);
  assert.match(matrix, /run-browser-project\.mjs "\$\{\{ matrix\.project \}\}" /);
  assert.match(matrix, /sandbox-browser-project-\$\{\{ matrix\.label \}\}-attempt-/);
  assert.match(matrix, /studio-browser-report-sandbox-\$\{\{ matrix\.label \}\}/);
  assert.equal((matrix.match(/npm ci/g) ?? []).length, 1);
  assert.match(matrix, /vite build/);
  assert.match(matrix, /ANTEROOM_SANDBOX_PREBUILT:\s*"1"/);
  const ports = Object.values(PROJECT_PORTS).flat();
  for (const project of ["desktop", "phone", "phone-webkit"]) {
    assert.equal(PROJECT_PORTS[project].length, 4, project);
  }
  const listeners = ports.flatMap(({ api, web }) => [api, web]);
  assert.equal(new Set(listeners).size, listeners.length, "shards must have isolated listeners");
  assert.match(gate, /browser-project-evidence\.mjs verify "/);
  assert.doesNotMatch(matrix, /identity-key\s*$/m);
  assert.doesNotMatch(matrix, /secrets\.|^\s*environment:|:\s*write\b/m);
  assert.match(matrix, /if: always\(\)/);
  assert.match(matrix, /retention-days: 7/);
  const hosted = text.split("\n  studio-browser-hosted:\n")[1].split("\n  studio-browser:\n")[0];
  assert.match(hosted, /needs: changes/);
  assert.doesNotMatch(hosted, /needs:.*studio-browser-projects/);
  assert.match(hosted, /npm run e2e:hosted -- --project=desktop/);
  assert.match(hosted, /npm run e2e:hosted -- --project=phone/);
  const hostedApiPorts = [...hosted.matchAll(/ANTEROOM_PORT=(\d+)/g)].map((m) => m[1]);
  const hostedWebPorts = [...hosted.matchAll(/ANTEROOM_WEB_PORT=(\d+)/g)].map((m) => m[1]);
  assert.equal(new Set(hostedApiPorts).size, 2);
  assert.equal(new Set(hostedWebPorts).size, 2);
});

test("rejects missing, duplicated, foreign or relabeled cases", () => {
  for (const shard of [
    [], [first[0]], [...first, second[0]], [first[0], first[0]],
    [first[0], { ...first[1], id: "b".repeat(64) }],
    [first[0], { ...first[1], project: "desktop" }],
    [first[0], { ...first[1], file: "b".repeat(64) }],
    [first[0], { ...first[1], id: [first[1].id] }],
  ]) {
    assert.throws(() => verifyCollections(full, [shard, second]));
  }
});

test("rejects incomplete or unsuccessful execution and malformed durations", () => {
  for (const attempts of [
    [], [attempt("interrupted")], [attempt("failed")],
    [{ ...attempt("passed"), duration: Infinity }], [attempt("passed", 1)],
  ]) {
    assert.throws(() => verifyCollections(full, [[{ ...first[0], attempts }, first[1]], second]));
  }
});

test("reporter includes only hashes and approved attempt metadata", (t) => {
  const directory = mkdtempSync(join(tmpdir(), "browser-evidence-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const output = join(directory, "profile.json");
  const previous = process.env.SANDBOX_BROWSER_EVIDENCE_FILE;
  process.env.SANDBOX_BROWSER_EVIDENCE_FILE = output;
  t.after(() => {
    if (previous === undefined) delete process.env.SANDBOX_BROWSER_EVIDENCE_FILE;
    else process.env.SANDBOX_BROWSER_EVIDENCE_FILE = previous;
  });
  const reporter = new BrowserEvidenceReporter();
  const sentinel = "private-value-sentinel";
  reporter.onBegin({ rootDir: directory }, { allTests: () => [{
    id: sentinel,
    title: sentinel,
    titlePath: () => ["", "phone", sentinel, sentinel],
    parent: { project: () => ({ name: "phone" }) },
    location: { file: join(directory, sentinel) },
    expectedStatus: "passed",
    results: [{ ...attempt("passed"), error: sentinel, stdout: [sentinel] }],
  }] });
  const key = join(directory, "identity-key");
  reporter.onEnd({ status: "passed" });
  assert.throws(() => readFileSync(output), { code: "ENOENT" });
  writeFileSync(key, Buffer.alloc(32, 1));
  reporter.onEnd({ status: "interrupted" });
  assert.throws(() => readFileSync(output), { code: "ENOENT" });
  reporter.onEnd({ status: "passed" });
  const evidence = readFileSync(output, "utf8");
  assert.ok(!evidence.includes(sentinel));
  const recorded = JSON.parse(evidence)[0];
  assert.deepEqual(recorded.attempts, [attempt("passed")]);
  assert.match(recorded.spec, /^[0-9a-f]{64}$/);
  for (const byte of [1, 2]) {
    writeFileSync(key, Buffer.alloc(32, byte));
    const nextOutput = join(directory, `probe-${byte}.json`);
    process.env.SANDBOX_BROWSER_EVIDENCE_FILE = nextOutput;
    reporter.onEnd({ status: "passed" });
    const next = JSON.parse(readFileSync(nextOutput))[0];
    assert.equal(next.id === recorded.id, byte === 1);
    assert.equal(next.file === recorded.file, byte === 1);
    assert.equal(next.spec === recorded.spec, byte === 1);
  }
});

test("verification inventory proves every corrected incident case passed first time and fails closed otherwise", () => {
  const key = Buffer.alloc(32, 7);
  const hash = (kind, value) => createHmac("sha256", key).update(kind + "\0" + value).digest("hex");
  const makeCase = ({ project, relativeFile, title }, expected = "passed") => ({
    id: hash("case", `${project}/${relativeFile}/${title}`),
    project,
    file: hash("file", relativeFile),
    spec: hash("spec", `${project}\0${relativeFile}\0${title}`),
    expected,
    attempts: [],
  });
  // The phone accessibility case is collected on desktop too, where it is skipped by design.
  const desktopSkip = makeCase({ ...BROWSER_REGRESSIONS[3], project: "desktop" }, "skipped");
  const baseFull = [...BROWSER_REGRESSIONS.map((regression) => makeCase(regression)), desktopSkip];
  const run = (row) => ({ ...row, attempts: [attempt(row.expected)] });
  const shard = (project, rows = baseFull) => rows.filter((row) => row.project === project).map(run);
  const collections = (rows = baseFull) => ["desktop", "phone", "phone-webkit"].map((project) => shard(project, rows));
  const meta = {
    regressions: ["desktop", "phone", "phone-webkit"].flatMap((project) => regressionIdentities(key, project)),
    target: "a".repeat(40),
    tree: "b".repeat(40),
    ciBlob: "c".repeat(40),
    runId: "42",
    attempt: "1",
  };

  const payload = buildVerificationInventory(baseFull, collections(), meta);
  assert.equal(payload.schema, 2);
  assert.equal(payload.cases.length, BROWSER_REGRESSIONS.length + 1);
  assert.deepEqual(payload.regressions.map(({ key_sha256 }) => key_sha256), BROWSER_REGRESSIONS.map(regressionKey).sort());
  assert.deepEqual(new Set(payload.regressions.map(({ case_id }) => case_id)).size, BROWSER_REGRESSIONS.length);
  assert.equal(BROWSER_REGRESSIONS.length, 6);
  // The supplemental reload case is required in WebKit only, where it retried.
  assert.deepEqual(BROWSER_REGRESSIONS.filter(({ relativeFile }) => relativeFile === "reloadMarketplaceFields.e2e.ts")
    .map(({ project }) => project), ["phone-webkit"]);
  // Titles and file names never leave the runner.
  for (const { title, relativeFile } of BROWSER_REGRESSIONS) {
    assert.ok(!JSON.stringify(payload).includes(title));
    assert.ok(!JSON.stringify(payload).includes(relativeFile));
  }

  // Each of the six cases, in either engine, fails closed when retried, skipped or absent.
  for (const [index, regression] of BROWSER_REGRESSIONS.entries()) {
    const target = baseFull[index];
    const withCase = (replacement) => {
      const rows = baseFull.map((row) => row.id === target.id ? replacement : row);
      return ["desktop", "phone", "phone-webkit"].map((project) => rows.filter((row) => row.project === project)
        .map((row) => row.attempts.length ? row : run(row)));
    };
    assert.throws(() => buildVerificationInventory(baseFull,
      withCase({ ...target, attempts: [attempt("failed"), attempt("passed", 1)] }), meta), /first attempt/, regression.project);
    assert.throws(() => buildVerificationInventory(baseFull,
      withCase({ ...target, expected: "skipped", attempts: [attempt("skipped")] }), meta), /first attempt/);
    const renamed = { ...makeCase({ ...regression, title: "other test" }), id: target.id };
    assert.throws(() => buildVerificationInventory(
      baseFull.map((row) => row.id === target.id ? renamed : row),
      collections(baseFull.map((row) => row.id === target.id ? renamed : row)), meta), /exactly one case/);
  }

  // A missing, extra or malformed identity, missing spec hashes and bad provenance are rejected.
  assert.throws(() => buildVerificationInventory(baseFull, collections(), { ...meta, regressions: meta.regressions.slice(1) }));
  assert.throws(() => buildVerificationInventory(baseFull, collections(),
    { ...meta, regressions: [...meta.regressions, meta.regressions[0]] }));
  assert.throws(() => buildVerificationInventory(baseFull, collections(), { ...meta, regressions: null }));
  assert.throws(() => buildVerificationInventory(
    baseFull.map(({ spec: _s, ...rest }) => rest),
    collections().map((rows) => rows.map(({ spec: _s, ...rest }) => rest)),
    meta,
  ));
  assert.throws(() => regressionIdentities(Buffer.alloc(16, 1), "phone"));
  assert.throws(() => regressionIdentities(key, "tablet"));
  assert.throws(() => buildVerificationInventory(baseFull, collections(), { ...meta, target: "short" }));
});

test("the opt-in WebKit incident binds both jeans cases for all three projects", () => {
  assert.equal(verificationRegressions(undefined), BROWSER_REGRESSIONS);
  assert.throws(() => verificationRegressions("unknown"), /Unknown browser verification incident/);
  const requiredCases = verificationRegressions("2742");
  const projects = ["desktop", "phone", "phone-webkit"];
  for (const project of projects) {
    assert.deepEqual(requiredCases.filter((row) => row.project === project).map((row) => row.relativeFile).sort(),
      ["confirmedJeansTag.e2e.ts", "taggedNumericSize.e2e.ts"]);
  }
  const key = Buffer.alloc(32, 7);
  const regressions = projects.flatMap((project) => regressionIdentities(key, project, requiredCases));
  const full = regressions.map(({ key_sha256: id, project, file, spec }) => ({
    id, project, file, spec, expected: "passed", attempts: [],
  }));
  const collections = projects.map((project) => full.filter((row) => row.project === project)
    .map((row) => ({ ...row, attempts: [attempt("passed")] })));
  const metadata = {
    requiredCases, regressions, target: "a".repeat(40), tree: "b".repeat(40), ciBlob: "c".repeat(40),
    runId: "42", attempt: "1",
  };
  assert.equal(buildVerificationInventory(full, collections, metadata).regressions.length, 6);
  assert.throws(() => buildVerificationInventory(full, collections, { ...metadata, requiredCases: BROWSER_REGRESSIONS }),
    /Invalid regression identities/);
  collections[2][0].attempts = [attempt("failed"), attempt("passed", 1)];
  assert.throws(() => buildVerificationInventory(full, collections, metadata), /first attempt/);
});

test("mergeShardEvidence combines disjoint shard files into executed.json and removes temporary shard files", (t) => {
  const dir = mkdtempSync(join(tmpdir(), "merge-shards-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const s1 = join(dir, "executed-shard-1.json");
  const s2 = join(dir, "executed-shard-2.json");
  writeFileSync(s1, JSON.stringify([actual[0]]));
  writeFileSync(s2, JSON.stringify([actual[1], actual[2]]));
  const merged = mergeShardEvidence(dir, [s1, s2]);
  assert.deepEqual(merged, actual);
  assert.deepEqual(JSON.parse(readFileSync(join(dir, "executed.json"), "utf8")), actual);
  assert.equal(existsSync(s1), false);
  assert.equal(existsSync(s2), false);

  const dupDir = mkdtempSync(join(tmpdir(), "merge-shards-dup-"));
  t.after(() => rmSync(dupDir, { recursive: true, force: true }));
  const d1 = join(dupDir, "executed-shard-1.json");
  const d2 = join(dupDir, "executed-shard-2.json");
  writeFileSync(d1, JSON.stringify([actual[0]]));
  writeFileSync(d2, JSON.stringify([actual[0]]));
  assert.throws(() => mergeShardEvidence(dupDir, [d1, d2]), /Duplicate or invalid case/);
  assert.equal(existsSync(join(dupDir, "executed.json")), false);
  assert.equal(existsSync(d1), false);
  assert.equal(existsSync(d2), false);

  const emptyDir = mkdtempSync(join(tmpdir(), "merge-shards-empty-"));
  t.after(() => rmSync(emptyDir, { recursive: true, force: true }));
  const e1 = join(emptyDir, "executed-shard-1.json");
  const e2 = join(emptyDir, "executed-shard-2.json");
  writeFileSync(e1, JSON.stringify([]));
  writeFileSync(e2, JSON.stringify([actual[0]]));
  assert.throws(() => mergeShardEvidence(emptyDir, [e1, e2]), /Empty or invalid shard evidence/);
  assert.equal(existsSync(e1), false);
  assert.equal(existsSync(e2), false);
});

test("split phone-webkit runners verify exact disjoint union and reject overlaps or gaps", () => {
  const base = projectEvidence();
  const [desktop, phone, webkit] = base;
  const key2 = Buffer.alloc(32, 99);
  const hash2 = (kind, value) => createHmac("sha256", key2).update(kind + "\0" + value).digest("hex");
  const full2 = BROWSER_REGRESSIONS.map((regression) => ({
    id: hash2("case", `${regression.project}/${regression.relativeFile}`),
    file: hash2("file", regression.relativeFile), project: regression.project,
    spec: hash2("spec", `${regression.project}\0${regression.relativeFile}\0${regression.title}`),
    expected: "passed", attempts: [],
  }));
  const webkit2All = full2.filter((r) => r.project === "phone-webkit").map((r) => ({ ...r, attempts: [attempt("passed")] }));
  const collection = "a".repeat(64);
  const split1 = { ...webkit, collection, cases: webkit.cases.slice(0, 1) };
  const split2 = {
    collection,
    metadata: { ...webkit.metadata, regressions: regressionIdentities(key2, "phone-webkit") },
    full: full2,
    cases: webkit2All.slice(1),
  };
  const expected = { ...desktop.metadata };
  delete expected.project;
  delete expected.regressions;
  const { full: complete, counts } = verifyProjectEvidence([desktop, phone, split1, split2], expected, "success");
  assert.equal(complete.length, BROWSER_REGRESSIONS.length);
  assert.equal(counts["phone-webkit"].collected, 3);
  for (const changed of [{ collection: "b".repeat(64) }, { collection: undefined },
    { cases: split2.cases.map((row) => ({ ...row, file: "c".repeat(64) })) },
    { cases: split2.cases.map((row) => ({ ...row, spec: "d".repeat(64) })) }]) {
    assert.throws(() => verifyProjectEvidence([desktop, phone, split1, { ...split2, ...changed }], expected, "success"));
  }
  // Overlapping case across split runners fails closed.
  const overlap = { ...split2, cases: webkit2All };
  assert.throws(() => verifyProjectEvidence([desktop, phone, split1, overlap], expected, "success"), /Duplicate or unknown/);
  // Missing case across split runners fails closed.
  const gap = { ...split2, cases: webkit2All.slice(2) };
  assert.throws(() => verifyProjectEvidence([desktop, phone, split1, gap], expected, "success"), /parity/);
});

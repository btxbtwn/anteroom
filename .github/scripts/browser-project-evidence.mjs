import { randomBytes, createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { regressionIdentities, verifyProjectCollections, buildVerificationInventory, verificationRegressions } from "./verify-browser-evidence.mjs";

export const projects = ["desktop", "phone", "phone-webkit"];
export const executionNode = "v22.23.5";
export const singleVmJob = "studio-browser-sandbox";
const sharedRuntimeFields = ["node", "arch", "imageOS"];
// GitHub can assign different Ubuntu image revisions to the independent
// project runners during a rollout. Each project still proves its own vetted
// runtime and records its image revision, but the revision need not be shared.
const runtimeFields = [...sharedRuntimeFields, "imageVersion"];
const vettedRuntimeValue = (value) => typeof value === "string" && /^[a-zA-Z0-9._-]{1,40}$/.test(value);
export const rerunGuidance = "After resolving the cause, choose Re-run all jobs for this workflow at the same commit. Do not use Re-run failed jobs or a named browser-check rerun: all three project artifacts must come from one attempt.";
const git = (...args) => execFileSync("git", args, { encoding: "utf8" }).trim();
const hash = (bytes) => createHash("sha256").update(bytes).digest("hex");
const read = (path) => {
  if (statSync(path).size > 1024 * 1024) throw new Error("Evidence too large");
  return JSON.parse(readFileSync(path, "utf8"));
};

function sourceIdentity() {
  const { GITHUB_SHA, GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT, ImageOS, ImageVersion } = process.env;
  const sha = git("rev-parse", "HEAD");
  if (process.env.GITHUB_ACTIONS !== "true" || sha !== GITHUB_SHA
    || !/^[1-9]\d*$/.test(GITHUB_RUN_ID ?? "") || !/^[1-9]\d*$/.test(GITHUB_RUN_ATTEMPT ?? "")
    || !/^[a-zA-Z0-9._-]{1,40}$/.test(ImageOS ?? "") || !/^[a-zA-Z0-9._-]{1,40}$/.test(ImageVersion ?? "")) {
    throw new Error("Missing or mismatched GitHub source/run provenance");
  }
  if (git("status", "--porcelain")) throw new Error("Browser evidence requires an unchanged checkout");
  const lock = readFileSync("package-lock.json");
  return {
    sha, tree: git("rev-parse", "HEAD^{tree}"), workflowBlob: git("rev-parse", "HEAD:.github/workflows/ci.yml"),
    run: GITHUB_RUN_ID, attempt: GITHUB_RUN_ATTEMPT, imageOS: ImageOS, imageVersion: ImageVersion,
    node: process.version, arch: process.arch,
    playwright: JSON.parse(lock).packages["node_modules/@playwright/test"].version,
    npmLock: hash(lock), pythonLock: hash(readFileSync("uv.lock")),
  };
}

export function verifyProjectEvidence(records, expected, dependencyResult) {
  if (dependencyResult !== "success") throw new Error("Every browser project must succeed");
  if (!Array.isArray(records) || records.length !== projects.length) throw new Error("Missing project artifacts");
  const execution = records[0]?.metadata;
  if (execution?.node !== executionNode || execution.arch !== "x64" || execution.imageOS !== "ubuntu26"
    || sharedRuntimeFields.some((field) => !vettedRuntimeValue(execution[field]))) {
    throw new Error("Invalid or unvetted browser execution runtime");
  }
  for (const record of records) {
    if (!record.metadata || Object.entries(expected).some(([key, value]) =>
      !runtimeFields.includes(key) && record.metadata[key] !== value)
      || sharedRuntimeFields.some((field) => record.metadata[field] !== execution[field])
      || !vettedRuntimeValue(record.metadata.imageVersion)) {
      throw new Error("Browser source, workflow, locks, runtime or attempt mismatch");
    }
  }
  // A runner vouches only for its own project's corrected cases.
  if (records.some(({ metadata }) => metadata.regressions !== undefined && (!Array.isArray(metadata.regressions)
    || metadata.regressions.some((regression) => regression?.project !== metadata.project)))) {
    throw new Error("A project's evidence names another project's regression case");
  }
  return verifyProjectCollections(records.map(({ metadata, full, cases }) => ({ project: metadata.project, full, cases })));
}

export function verifySingleVmEvidence(records, expected, dependencyResult) {
  const execution = records?.[0]?.metadata?.execution;
  if (!execution || execution.job !== singleVmJob || !/^[a-f0-9]{64}$/.test(execution.id ?? "")
    || !/^[a-f0-9]{64}$/.test(execution.runner ?? "") || !/^Python 3\.12\.\d+$/.test(execution.python ?? "")
    || ["chromium", "webkit"].some((engine) => !/^[0-9]+(?:\.[0-9]+)+$/.test(execution.browsers?.[engine] ?? ""))) {
    throw new Error("Missing or invalid single-VM execution provenance");
  }
  if (records.some(({ metadata }) => JSON.stringify(metadata?.execution) !== JSON.stringify(execution))) {
    throw new Error("Mixed single-VM execution provenance");
  }
  if (!Array.isArray(records) || records.some(({ metadata }) => metadata?.imageVersion !== records[0]?.metadata?.imageVersion)) {
    throw new Error("Mixed single-VM runner image provenance");
  }
  return verifyProjectEvidence(records, expected, dependencyResult);
}

export function mergeRunnerShardRecords(project, shardRecords) {
  if (!Array.isArray(shardRecords) || shardRecords.length < 2) {
    throw new Error("Expected at least two runner shard records");
  }
  const base = shardRecords[0];
  const baseMeta = base?.metadata;
  if (!baseMeta || baseMeta.project !== project) throw new Error("Mismatched runner shard project");
  const baseProjectFull = (base.full ?? []).filter((row) => row.project === project);
  if (!baseProjectFull.length) throw new Error("Empty runner shard full collection");
  const seenIndices = new Set();
  const mergedCases = [];
  const provenanceKeys = ["sha", "tree", "workflowBlob", "run", "attempt", "npmLock", "pythonLock", "playwright", "node", "arch", "imageOS", "project"];
  for (const shard of shardRecords) {
    const meta = shard?.metadata;
    if (!meta || provenanceKeys.some((key) => meta[key] !== baseMeta[key]) || !vettedRuntimeValue(meta.imageVersion)) {
      throw new Error("Runner shard provenance mismatch");
    }
    const projectFull = (shard.full ?? []).filter((row) => row.project === project);
    if (projectFull.length !== baseProjectFull.length || (shard.full ?? []).length !== (base.full ?? []).length) {
      throw new Error("Runner shard full collection mismatch");
    }
    const indexById = new Map(projectFull.map((row, idx) => [row.id, { idx, row }]));
    if (!Array.isArray(shard.cases) || !shard.cases.length) {
      throw new Error("Empty runner shard execution");
    }
    for (const executed of shard.cases) {
      const match = indexById.get(executed.id);
      if (!match || executed.project !== project || match.row.file !== executed.file || match.row.spec !== executed.spec) {
        throw new Error("Runner shard executed case does not match its collection");
      }
      if (seenIndices.has(match.idx)) {
        throw new Error("Duplicate case across runner shards");
      }
      seenIndices.add(match.idx);
      const canonical = baseProjectFull[match.idx];
      mergedCases.push({
        ...executed,
        id: canonical.id,
        file: canonical.file,
        spec: canonical.spec,
      });
    }
  }
  if (seenIndices.size !== baseProjectFull.length) {
    throw new Error("Incomplete case union across runner shards");
  }
  return {
    metadata: { ...baseMeta, runnerShards: shardRecords.length },
    full: base.full,
    cases: mergedCases,
  };
}

function loadProjectRecord(directory, name, attempt) {
  const single = join(directory, `sandbox-browser-project-${name}-attempt-${attempt}`);
  if (existsSync(single)) {
    return { metadata: read(join(single, "metadata.json")), full: read(join(single, "full.json")), cases: read(join(single, "executed.json")) };
  }
  const shardDirs = [1, 2].map((index) => join(directory, `sandbox-browser-project-${name}-shard-${index}-of-2-attempt-${attempt}`));
  if (shardDirs.every((dir) => existsSync(dir))) {
    const records = shardDirs.map((dir) => ({
      metadata: read(join(dir, "metadata.json")),
      full: read(join(dir, "full.json")),
      cases: read(join(dir, "executed.json")),
    }));
    return mergeRunnerShardRecords(name, records);
  }
  return { metadata: read(join(single, "metadata.json")), full: read(join(single, "full.json")), cases: read(join(single, "executed.json")) };
}

function main() {
  const [mode, directory, project] = process.argv.slice(2);
  const expected = sourceIdentity();
  if (mode === "start-single-vm") {
    if (process.env.GITHUB_JOB !== singleVmJob || !process.env.RUNNER_NAME
      || expected.node !== executionNode || expected.arch !== "x64" || expected.imageOS !== "ubuntu26") {
      throw new Error("Unvetted single-VM execution job");
    }
    const browsers = JSON.parse(execFileSync(process.execPath, ["--input-type=module", "-e",
      'import {chromium,webkit} from "@playwright/test"; const versions={}; for (const [name,type] of Object.entries({chromium,webkit})) { const b=await type.launch(); versions[name]=b.version(); await b.close(); } console.log(JSON.stringify(versions));'], { encoding: "utf8", timeout: 60000 }));
    mkdirSync(directory, { recursive: true });
    writeFileSync(join(directory, "execution.json"), JSON.stringify({ source: expected, execution: {
      id: randomBytes(32).toString("hex"), job: singleVmJob, runner: hash(process.env.RUNNER_NAME),
      python: execFileSync(".venv/bin/python", ["--version"], { encoding: "utf8" }).trim(), browsers,
    } }), { flag: "wx" });
    return;
  }
  if (mode === "prepare" || mode === "prepare-single-vm") {
    if (!projects.includes(project)) throw new Error("Unknown browser project");
    if (expected.node !== executionNode) throw new Error(`Browser execution requires Node ${executionNode}`);
    if (read("node_modules/@playwright/test/package.json").version !== expected.playwright) throw new Error("Unlocked Playwright");
    mkdirSync(directory, { recursive: true });
    const key = randomBytes(32);
    writeFileSync(join(directory, "identity-key"), key, { flag: "wx", mode: 0o600 });
    let execution;
    if (mode === "prepare-single-vm") {
      const context = read(join(directory, "../execution.json"));
      if (JSON.stringify(context.source) !== JSON.stringify(expected) || process.env.GITHUB_JOB !== singleVmJob
        || context.execution.runner !== hash(process.env.RUNNER_NAME ?? "")) throw new Error("Single-VM source/runtime changed");
      execution = context.execution;
    }
    const requiredCases = verificationRegressions(process.env.VERIFICATION_INCIDENT);
    writeFileSync(join(directory, "metadata.json"), JSON.stringify({
      ...expected, project, regressions: regressionIdentities(key, project, requiredCases),
      ...(execution ? { execution } : {}),
    }), { flag: "wx" });
    return;
  }
  if (mode !== "verify" && mode !== "verify-single-vm") throw new Error("Use prepare or verify");
  const records = projects.map((name) => loadProjectRecord(directory, name, expected.attempt));
  const verify = mode === "verify-single-vm" ? verifySingleVmEvidence : verifyProjectEvidence;
  const { full, collections, counts } = verify(records, expected, process.env.PROJECTS_RESULT);
  const cases = collections.flatMap((rows, index) => rows.map(({ id, project: name, file, expected: status, attempts }) => ({
    id, project: name, file, expected: status, shard: index + 1,
    attempts: attempts.map(({ status: outcome, duration, retry }) => ({ status: outcome, duration, retry })),
  })));
  mkdirSync(join(directory, "evidence"));
  const execution = Object.fromEntries(runtimeFields.map((field) => [field, records[0].metadata[field]]));
  const validator = Object.fromEntries(runtimeFields.map((field) => [field, expected[field]]));
  const runtimes = records.map(({ metadata }) => ({
    project: metadata.project,
    ...Object.fromEntries(runtimeFields.map((field) => [field, metadata[field]])),
  }));
  writeFileSync(join(directory, "evidence/profile.json"), JSON.stringify({ schema: 1, provenance: { ...expected, ...execution }, validator, runtimes,
    ...(mode === "verify-single-vm" ? { execution: records[0].metadata.execution } : {}), counts, cases }), { flag: "wx" });
  if (process.env.VERIFICATION_BROWSER_INVENTORY_PATH) {
    // Each project's runner hashed its own corrected cases with its own key.
    const payload = buildVerificationInventory(full, collections, {
      regressions: records.flatMap(({ metadata }) => metadata.regressions ?? []),
      target: expected.sha, tree: expected.tree, ciBlob: expected.workflowBlob,
      runId: expected.run, attempt: expected.attempt,
      requiredCases: verificationRegressions(process.env.VERIFICATION_INCIDENT),
    });
    writeFileSync(process.env.VERIFICATION_BROWSER_INVENTORY_PATH, JSON.stringify(payload) + "\n", { flag: "wx" });
  }
  console.log(`Verified ${cases.length} sandbox cases across all three browser projects.`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try { main(); }
  catch (error) {
    console.error(`Sandbox browser evidence failed: ${error.message}`);
    console.error(rerunGuidance);
    process.exitCode = 1;
  }
}

// Shared CI/local execution entry point. Run from anteroom after locked setup.
import { spawn, spawnSync, execFileSync } from "node:child_process";
import { randomBytes, createHash } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { projects, singleVmJob } from "./browser-project-evidence.mjs";
import { verifyProjectCollections } from "./verify-browser-evidence.mjs";

export const PROJECT_PORTS = Object.freeze({
  desktop: Object.freeze([
    { api: "4329", web: "5184" },
    { api: "4335", web: "5190" },
    { api: "4345", web: "5200" },
    { api: "4351", web: "5206" },
  ]),
  phone: Object.freeze([
    { api: "4331", web: "5186" },
    { api: "4337", web: "5192" },
    { api: "4347", web: "5202" },
    { api: "4353", web: "5208" },
  ]),
  "phone-webkit": Object.freeze([
    { api: "4333", web: "5188" },
    { api: "4339", web: "5194" },
    { api: "4349", web: "5204" },
    { api: "4355", web: "5210" },
  ]),
});

export function mergeShardEvidence(directory, shardFiles) {
  try {
    const merged = [];
    const seen = new Set();
    for (const file of shardFiles) {
      const cases = JSON.parse(readFileSync(file, "utf8"));
      if (!Array.isArray(cases) || !cases.length) throw new Error(`Empty or invalid shard evidence: ${file}`);
      for (const row of cases) {
        if (typeof row?.id !== "string" || seen.has(row.id)) throw new Error("Duplicate or invalid case across shards");
        seen.add(row.id);
        merged.push(row);
      }
    }
    writeFileSync(join(directory, "executed.json"), JSON.stringify(merged), { flag: "wx" });
    return merged;
  } finally {
    for (const file of shardFiles) rmSync(file, { force: true });
  }
}

const activeShardPids = new Set();

function runAsync(args, env, timeoutMs = 40 * 60 * 1000) {
  return new Promise((resolvePromise) => {
    const child = spawn(args[0], args.slice(1), { env, stdio: ["ignore", "pipe", "pipe"], detached: true });
    if (child.pid) activeShardPids.add(child.pid);
    const chunks = [];
    child.stdout.on("data", (chunk) => chunks.push(chunk));
    child.stderr.on("data", (chunk) => chunks.push(chunk));
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      try { process.kill(-child.pid, "SIGTERM"); }
      catch { child.kill("SIGTERM"); }
    }, timeoutMs);
    child.on("error", (error) => {
      clearTimeout(timer);
      if (child.pid) activeShardPids.delete(child.pid);
      resolvePromise({ status: null, signal: null, error, output: Buffer.concat(chunks).toString("utf8") });
    });
    child.on("close", (status, signal) => {
      clearTimeout(timer);
      if (child.pid) activeShardPids.delete(child.pid);
      resolvePromise({
        status,
        signal: timedOut ? "TIMEOUT" : signal,
        error: null,
        output: Buffer.concat(chunks).toString("utf8"),
      });
    });
  });
}

async function main() {
  const [project, rootArg, localFlag] = process.argv.slice(2);
  if ((!projects.includes(project) && project !== "verify-local") || !rootArg || (localFlag && localFlag !== "--local")) {
    throw new Error("Use project output-root [--local]");
  }
  const local = localFlag === "--local";
  if (local && process.env.GITHUB_ACTIONS === "true") throw new Error("Local profiles cannot produce CI evidence");
  const root = resolve(rootArg);
  if (project === "verify-local") {
    if (process.env.GITHUB_ACTIONS === "true") throw new Error("Local profiles cannot produce CI evidence");
    const records = projects.map((name) => {
      const path = join(root, `sandbox-browser-project-${name}-attempt-local`);
      const read = (file) => JSON.parse(readFileSync(join(path, file)));
      return { project: name, full: read("full.json"), cases: read("executed.json"), metadata: read("metadata.json"), timing: read("timing.json") };
    });
    if (records.some((r) => r.metadata.kind !== "local-profile-only" || r.metadata.project !== r.project
      || JSON.stringify(r.metadata.source) !== JSON.stringify(records[0].metadata.source))) throw new Error("Mixed local source");
    const { counts } = verifyProjectCollections(records);
    writeFileSync(join(root, "local-summary.json"), JSON.stringify({ kind: "local-profile-only", counts,
      runs: records.map(({ metadata, timing }) => ({ ...metadata, timing })) }), { flag: "wx" });
    console.log(JSON.stringify(counts));
    return;
  }
  const runnerShardSpec = process.env.SANDBOX_RUNNER_SHARD || "1/1";
  const runnerMatch = /^([1-9]\d*)\/([1-9]\d*)$/.exec(runnerShardSpec);
  if (!runnerMatch) throw new Error(`Invalid SANDBOX_RUNNER_SHARD: ${runnerShardSpec}`);
  const runnerShard = Number(runnerMatch[1]);
  const runnerTotal = Number(runnerMatch[2]);
  if (runnerShard > runnerTotal) throw new Error(`Invalid SANDBOX_RUNNER_SHARD: ${runnerShardSpec}`);
  const artifactSuffix = runnerTotal > 1 ? `${project}-shard-${runnerShard}-of-${runnerTotal}` : project;
  const directory = join(root, `sandbox-browser-project-${artifactSuffix}-attempt-${local ? "local" : process.env.GITHUB_RUN_ATTEMPT}`);
  if (existsSync(directory)) throw new Error("Refusing stale project output");
  mkdirSync(directory, { recursive: true });
  const git = (...args) => execFileSync("git", args, { encoding: "utf8" }).trim();
  const hash = (value) => createHash("sha256").update(value).digest("hex");
  function localSource() {
    return { head: git("rev-parse", "HEAD"), tree: git("rev-parse", "HEAD^{tree}"),
      patch: hash(git("diff", "--binary", "HEAD")),
      untracked: git("-C", "..", "ls-files", "--others", "--exclude-standard").split("\n").filter(Boolean)
        .map((path) => ({ path, hash: hash(readFileSync(join("..", path))) })) };
  }
  const source = local ? localSource() : null;
  const ports = PROJECT_PORTS[project];
  const explicitPort = Boolean(process.env.ANTEROOM_PORT || process.env.ANTEROOM_WEB_PORT);
  const shardSetting = process.env.SANDBOX_PROJECT_SHARDS;
  const shardCount = explicitPort
    ? 1
    : shardSetting === undefined || shardSetting === ""
      ? ports.length
      : Number(shardSetting);
  if (!Number.isInteger(shardCount) || shardCount < 1 || shardCount > ports.length || shardCount % runnerTotal !== 0) {
    throw new Error(`Invalid SANDBOX_PROJECT_SHARDS: ${shardSetting}`);
  }
  const shardsPerRunner = shardCount / runnerTotal;
  const shardStartIndex = (runnerShard - 1) * shardsPerRunner;
  const started = Date.now();
  const env = { ...process.env, CI: "true", PROJECT: project,
    ANTEROOM_PORT: process.env.ANTEROOM_PORT || ports[0].api,
    ANTEROOM_WEB_PORT: process.env.ANTEROOM_WEB_PORT || ports[0].web,
    ANTEROOM_SANDBOX_DIR: join(directory, "sandbox-data"), VITE_CACHE_DIR: join(directory, "vite"),
    PLAYWRIGHT_HTML_OUTPUT_DIR: join(directory, "report") };
  function run(args, extra = {}) {
    const result = spawnSync(args[0], args.slice(1), { env: { ...env, ...extra }, stdio: "inherit", timeout: 40 * 60 * 1000 });
    if (result.error || result.status !== 0) throw new Error(`Browser command failed (${result.signal ?? result.status}): ${args[0]}`);
  }
  const prepareMode = process.env.GITHUB_JOB === singleVmJob ? "prepare-single-vm" : "prepare";
  if (local) {
    writeFileSync(join(directory, "identity-key"), randomBytes(32), { flag: "wx", mode: 0o600 });
    writeFileSync(join(directory, "metadata.json"), JSON.stringify({ kind: "local-profile-only", project, source,
      node: process.version, platform: process.platform, arch: process.arch,
      python: execFileSync(".venv/bin/python", ["--version"], { encoding: "utf8" }).trim(),
      playwright: JSON.parse(readFileSync("node_modules/@playwright/test/package.json")).version,
    }), { flag: "wx" });
  } else {
    run([process.execPath, "../.github/scripts/browser-project-evidence.mjs", prepareMode, directory, project]);
  }
  run(["npm", "run", "e2e", "--", "--list", "--reporter=../.github/scripts/browser-evidence-reporter.mjs"],
    { SANDBOX_BROWSER_EVIDENCE_FILE: join(directory, "full.json") });
  if (shardCount === 1) {
    run(["npm", "run", "e2e", "--", `--project=${project}`, "--workers=1", `--output=${join(directory, "results")}`],
      { SANDBOX_BROWSER_EVIDENCE_FILE: join(directory, "executed.json") });
  } else {
    const localShardIndices = Array.from({ length: shardsPerRunner }, (_, offset) => shardStartIndex + offset);
    const shardFiles = localShardIndices.map((index) => join(directory, `executed-shard-${index + 1}.json`));
    const stopActiveShards = (signal) => {
      for (const pid of activeShardPids) {
        try { process.kill(-pid, "SIGTERM"); }
        catch { /* shard already exited */ }
      }
      process.exit(signal === "SIGINT" ? 130 : 143);
    };
    process.once("SIGINT", stopActiveShards);
    process.once("SIGTERM", stopActiveShards);
    let results;
    try {
      results = await Promise.all(localShardIndices.map((index, localPos) => {
        const shard = index + 1;
        return runAsync(
          ["npm", "run", "e2e", "--", `--project=${project}`, `--shard=${shard}/${shardCount}`, "--workers=1",
            `--output=${join(directory, "results", `shard-${shard}`)}`],
          {
            ...env,
            ANTEROOM_PORT: ports[index].api,
            ANTEROOM_WEB_PORT: ports[index].web,
            ANTEROOM_SANDBOX_DIR: join(directory, `sandbox-data-${shard}`),
            VITE_CACHE_DIR: join(directory, `vite-${shard}`),
            PLAYWRIGHT_HTML_OUTPUT_DIR: join(directory, "report", `shard-${shard}`),
            SANDBOX_BROWSER_EVIDENCE_FILE: shardFiles[localPos],
          },
        );
      }));
    } finally {
      process.off("SIGINT", stopActiveShards);
      process.off("SIGTERM", stopActiveShards);
    }
    for (const [localPos, result] of results.entries()) {
      const shard = localShardIndices[localPos] + 1;
      console.log(`--- ${project} shard ${shard}/${shardCount} ---`);
      if (result.output) process.stdout.write(result.output);
    }
    const failed = results
      .map((result, localPos) => ({ shard: localShardIndices[localPos] + 1, ...result }))
      .filter((result) => result.error || result.status !== 0);
    if (failed.length) {
      for (const file of shardFiles) rmSync(file, { force: true });
      throw new Error(failed.map((f) => `${project} shard ${f.shard}/${shardCount} failed (${f.signal ?? f.status ?? f.error?.message})`).join("; "));
    }
    mergeShardEvidence(directory, shardFiles);
  }
  if (local && JSON.stringify(localSource()) !== JSON.stringify(source)) throw new Error("Local checkout changed during execution");
  if (!local) {
    // Recheck the source, locks, installed package and execution context after the tests.
    const check = join(root, `post-${project}`);
    run([process.execPath, "../.github/scripts/browser-project-evidence.mjs", prepareMode, check, project]);
  }
  writeFileSync(join(directory, "timing.json"), JSON.stringify({ project, kind: local ? "local-profile-only" : "github-actions",
    shards: shardCount, started: new Date(started).toISOString(), completed: new Date().toISOString(), elapsedMs: Date.now() - started }), { flag: "wx" });
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main().catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
  });
}

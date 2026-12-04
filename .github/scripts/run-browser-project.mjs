// Shared CI/local execution entry point. Run from anteroom after locked setup.
import { spawnSync, execFileSync } from "node:child_process";
import { randomBytes, createHash } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { projects } from "./browser-project-evidence.mjs";
import { verifyProjectCollections } from "./verify-browser-evidence.mjs";

const [project, rootArg, localFlag] = process.argv.slice(2);
if ((!projects.includes(project) && project !== "verify-local") || !rootArg || (localFlag && localFlag !== "--local")) throw new Error("Use project output-root [--local]");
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
  process.exit(0);
}
const directory = join(root, `sandbox-browser-project-${project}-attempt-${local ? "local" : process.env.GITHUB_RUN_ATTEMPT}`);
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
const PROJECT_PORTS = {
  desktop: { api: "4329", web: "5184" },
  phone: { api: "4331", web: "5186" },
  "phone-webkit": { api: "4333", web: "5188" },
};
const ports = PROJECT_PORTS[project];
const started = Date.now();
const env = { ...process.env, CI: "true", PROJECT: project,
  ANTEROOM_PORT: process.env.ANTEROOM_PORT || ports.api,
  ANTEROOM_WEB_PORT: process.env.ANTEROOM_WEB_PORT || ports.web,
  ANTEROOM_SANDBOX_DIR: join(directory, "sandbox-data"), VITE_CACHE_DIR: join(directory, "vite"),
  PLAYWRIGHT_HTML_OUTPUT_DIR: join(directory, "report") };
function run(args, extra = {}) {
  const result = spawnSync(args[0], args.slice(1), { env: { ...env, ...extra }, stdio: "inherit", timeout: 40 * 60 * 1000 });
  if (result.error || result.status !== 0) throw new Error(`Browser command failed (${result.signal ?? result.status}): ${args[0]}`);
}
try {
  if (local) {
    writeFileSync(join(directory, "identity-key"), randomBytes(32), { flag: "wx", mode: 0o600 });
    writeFileSync(join(directory, "metadata.json"), JSON.stringify({ kind: "local-profile-only", project, source,
      node: process.version, platform: process.platform, arch: process.arch,
      python: execFileSync(".venv/bin/python", ["--version"], { encoding: "utf8" }).trim(),
      playwright: JSON.parse(readFileSync("node_modules/@playwright/test/package.json")).version,
    }), { flag: "wx" });
  } else {
    run([process.execPath, "../.github/scripts/browser-project-evidence.mjs", "prepare-single-vm", directory, project]);
  }
  run(["npm", "run", "e2e", "--", "--list", "--reporter=../.github/scripts/browser-evidence-reporter.mjs"],
    { SANDBOX_BROWSER_EVIDENCE_FILE: join(directory, "full.json") });
  run(["npm", "run", "e2e", "--", `--project=${project}`, "--workers=1", `--output=${join(directory, "results")}`],
    { SANDBOX_BROWSER_EVIDENCE_FILE: join(directory, "executed.json") });
  if (local && JSON.stringify(localSource()) !== JSON.stringify(source)) throw new Error("Local checkout changed during execution");
  if (!local) {
    // Recheck the source, locks, installed package and execution context after the tests.
    const check = join(root, `post-${project}`);
    run([process.execPath, "../.github/scripts/browser-project-evidence.mjs", "prepare-single-vm", check, project]);
  }
  writeFileSync(join(directory, "timing.json"), JSON.stringify({ project, kind: local ? "local-profile-only" : "github-actions",
    started: new Date(started).toISOString(), completed: new Date().toISOString(), elapsedMs: Date.now() - started }), { flag: "wx" });
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}

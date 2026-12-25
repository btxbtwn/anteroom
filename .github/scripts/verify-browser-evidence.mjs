import { createHash, createHmac } from "node:crypto";
import { execFileSync } from "node:child_process";
import { readFileSync, statSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const projects = ["desktop", "phone", "phone-webkit"];
const outcomes = ["passed", "failed", "skipped", "timedOut"];
const digest = /^[0-9a-f]{64}$/;
const gitSha = /^[0-9a-f]{40}$/;
const limit = 1024 * 1024;

// The corrected browser cases of incident #2617
// (.github/recovery/incident-2617.json, required_browser and
// supplemental_browser). Each must run in its
// project and pass on its first attempt. Titles never leave the runner: the
// published inventory carries only hashes.
export const BROWSER_REGRESSIONS = Object.freeze([
  ...["desktop", "phone", "phone-webkit"].map((project) => ({
    project,
    relativeFile: "taggedNumericSize.e2e.ts",
    repoFile: "anteroom/e2e/taggedNumericSize.e2e.ts",
    title: "a tagged women's jeans size survives saving and reloading General",
  })),
  ...["phone", "phone-webkit"].map((project) => ({
    project,
    relativeFile: "accessibility.e2e.ts",
    repoFile: "anteroom/e2e/accessibility.e2e.ts",
    title: "xs, icon-xs, and aligned buttons have centered 44 point hit areas on a phone",
  })),
  // Supplemental: failed its first attempt and passed on retry in phone-webkit
  // on ed0eba34. Its spec is unchanged; the target must pass it first time.
  {
    project: "phone-webkit",
    relativeFile: "reloadMarketplaceFields.e2e.ts",
    repoFile: "anteroom/e2e/reloadMarketplaceFields.e2e.ts",
    title: "a saved reload recovers from a failed form read by returning to the tab",
  },
].map(Object.freeze));

export function verificationRegressions(incident) {
  if (!incident || incident === "2617") return BROWSER_REGRESSIONS;
  if (incident !== "2742") throw new Error("Unknown browser verification incident");
  const manifest = JSON.parse(readFileSync(new URL("../recovery/incident-2742.json", import.meta.url), "utf8"));
  return manifest.required_browser.map(({ project, file, title }) => ({
    project, repoFile: file, relativeFile: file.replace(/^anteroom\/e2e\//, ""), title,
  }));
}

export const regressionKey = ({ project, repoFile, title }) =>
  createHash("sha256").update(`${project}\0${repoFile}\0${title}`).digest("hex");

function inventory(cases, executed, requireSpec = false) {
  if (!Array.isArray(cases) || !cases.length) throw new Error("Empty inventory");
  const entries = new Map();
  for (const row of cases) {
    const { id, file, project, expected, attempts, spec } = row;
    const validSpec = spec === undefined
      ? !requireSpec
      : typeof spec === "string" && digest.test(spec);
    if (typeof id !== "string" || typeof file !== "string" || !digest.test(id) || !digest.test(file)
      || !validSpec || !projects.includes(project) || entries.has(id)
      || !["passed", "failed", "skipped"].includes(expected) || !Array.isArray(attempts)
      || attempts.some(({ status, duration, retry }, index) => !outcomes.includes(status)
        || !Number.isFinite(duration) || duration < 0 || retry !== index)
      || (executed ? !attempts.length || attempts.at(-1).status !== expected : attempts.length > 0)) {
      throw new Error("Invalid, duplicate or incomplete case");
    }
    entries.set(id, { project, file, expected, spec });
  }
  return entries;
}

export function verifyCollections(full, collections, requireSpec = false) {
  const complete = inventory(full, false, requireSpec);
  const shards = collections.map((cases) => inventory(cases, true, requireSpec));
  const actual = collections.flat();
  const recorded = inventory(actual, true, requireSpec);
  const sameCase = (id, row) => {
    const original = complete.get(id);
    return original?.project === row.project && original.file === row.file
      && original.spec === row.spec
      && (original.expected === "passed" || original.expected === row.expected);
  };
  if (projects.some((project) => !full.some((row) => row.project === project))
    || recorded.size !== complete.size
    || [...recorded].some(([id, row]) => !sameCase(id, row))) {
    throw new Error("Sandbox collection parity failed");
  }

  return Object.fromEntries(projects.map((project) => {
    const cases = actual.filter((row) => row.project === project);
    return [project, {
      collected: cases.length,
      shardCounts: shards.map((shard) => cases.filter(({ id }) => shard.has(id)).length),
      skipped: cases.filter(({ expected }) => expected === "skipped").length,
      expectedFailures: cases.filter(({ expected }) => expected === "failed").length,
      retried: cases.filter(({ attempts }) => attempts.length > 1).length,
    }];
  }));
}

export function verifyProjectCollections(records) {
  if (!Array.isArray(records) || ![3, 4].includes(records.length) || records.some((r) => !projects.includes(r.project))) throw new Error("Missing project evidence");
  const full = [];
  const collections = projects.map((project) => {
    const matches = records.filter((record) => record.project === project);
    if (matches.length !== (project === "phone-webkit" && records.length === 4 ? 2 : 1)) throw new Error("Missing or duplicate project evidence");
    const [base] = matches;
    const baseProjectFull = base.full.filter((row) => row.project === project);
    const mergedCases = [];
    const seenIndices = new Set();
    for (const record of matches) {
      inventory(record.full, false, true);
      if (projects.some((name) => !record.full.some((row) => row.project === name))
        || !Array.isArray(record.cases) || record.cases.some((row) => row.project !== project)) {
        throw new Error("Wrong project evidence");
      }
      const recordProjectFull = record.full.filter((row) => row.project === project);
      if (record.full.length !== base.full.length || recordProjectFull.length !== baseProjectFull.length) {
        throw new Error("Project shard collections disagree");
      }
      if (matches.length === 1) {
        mergedCases.push(...record.cases);
      } else {
        if (!digest.test(record.collection ?? "") || record.collection !== base.collection || !record.cases.length) {
          throw new Error("Project shard collections disagree");
        }
        const indexById = new Map(recordProjectFull.map((row, index) => [row.id, index]));
        for (const row of record.cases) {
          const index = indexById.get(row.id);
          if (index === undefined || seenIndices.has(index)) {
            throw new Error("Duplicate or unknown case across project shard runners");
          }
          const source = recordProjectFull[index];
          if (row.file !== source.file || row.spec !== source.spec || source.expected !== baseProjectFull[index].expected) {
            throw new Error("Project shard identity mismatch");
          }
          seenIndices.add(index);
          const canonical = baseProjectFull[index];
          mergedCases.push({
            ...row,
            id: canonical.id,
            file: canonical.file,
            ...(canonical.spec !== undefined ? { spec: canonical.spec } : {}),
          });
        }
      }
    }
    // Each runner keeps its own private key. Compare its execution against its
    // own unfiltered collection, then combine the three disjoint projects.
    full.push(...baseProjectFull);
    return mergedCases;
  });
  return { full, collections, counts: verifyCollections(full, collections, true) };
}

export function regressionIdentities(key, project, cases = BROWSER_REGRESSIONS) {
  if (!Buffer.isBuffer(key) || key.length !== 32) throw new Error("Invalid evidence key");
  if (!projects.includes(project)) throw new Error("Unknown browser project");
  const hash = (kind, value) => createHmac("sha256", key).update(kind + "\0" + value).digest("hex");
  return cases.filter((regression) => regression.project === project).map((regression) => ({
    key_sha256: regressionKey(regression),
    project,
    file: hash("file", regression.relativeFile),
    spec: hash("spec", `${project}\0${regression.relativeFile}\0${regression.title}`),
  }));
}

export function buildVerificationInventory(full, collections, {
  regressions,
  target,
  tree,
  ciBlob,
  runId,
  attempt,
  requiredCases = BROWSER_REGRESSIONS,
}) {
  const expectedKeys = requiredCases.map(regressionKey).sort();
  if (!Array.isArray(regressions) || regressions.some((regression) => !regression
    || typeof regression.key_sha256 !== "string" || !digest.test(regression.key_sha256)
    || typeof regression.file !== "string" || !digest.test(regression.file)
    || typeof regression.spec !== "string" || !digest.test(regression.spec)
    || !projects.includes(regression.project))
    || JSON.stringify(regressions.map(({ key_sha256 }) => key_sha256).sort()) !== JSON.stringify(expectedKeys)) {
    throw new Error("Invalid regression identities");
  }
  for (const sha of [target, tree, ciBlob]) {
    if (typeof sha !== "string" || !gitSha.test(sha)) {
      throw new Error("Invalid Git SHA provenance for browser verification inventory");
    }
  }
  if (!/^[1-9]\d*$/.test(String(runId ?? "")) || !/^[1-9]\d*$/.test(String(attempt ?? ""))) {
    throw new Error("Invalid run/attempt provenance for browser verification inventory");
  }
  verifyCollections(full, collections, true);
  const actual = collections.flat();
  const proven = regressions.map((regression) => {
    const declared = requiredCases.find((item) => regressionKey(item) === regression.key_sha256);
    const fullMatches = full.filter((row) => row.spec === regression.spec);
    const actualMatches = actual.filter((row) => row.spec === regression.spec);
    if (declared.project !== regression.project
      || fullMatches.length !== 1 || actualMatches.length !== 1 || fullMatches[0].id !== actualMatches[0].id) {
      throw new Error("Expected exactly one case for every corrected browser test across full and executed inventories");
    }
    const [matchedFull] = fullMatches;
    const [matchedActual] = actualMatches;
    if (matchedFull.project !== regression.project
      || matchedFull.file !== regression.file
      || matchedFull.expected !== "passed"
      || matchedActual.project !== regression.project
      || matchedActual.file !== regression.file
      || matchedActual.expected !== "passed"
      || matchedActual.attempts.length !== 1
      || matchedActual.attempts[0].status !== "passed"
      || matchedActual.attempts[0].retry !== 0) {
      throw new Error("Every corrected browser test must pass on first attempt without skip or retry");
    }
    return { key_sha256: regression.key_sha256, project: regression.project, case_id: matchedActual.id };
  });
  if (new Set(proven.map(({ case_id }) => case_id)).size !== proven.length) {
    throw new Error("Corrected browser tests must be distinct cases");
  }
  const shards = new Map(collections.flatMap((rows, index) => rows.map(({ id }) => [id, index + 1])));
  return {
    schema: 2,
    target,
    tree,
    ci_blob: ciBlob,
    run_id: String(runId),
    attempt: String(attempt),
    regressions: proven.sort((left, right) => left.key_sha256.localeCompare(right.key_sha256)),
    full: full.map(({ id, project, file, expected }) => ({ id, project, file, expected })),
    cases: actual.map(({ id, project, file, expected, attempts }) => ({
      id,
      project,
      file,
      shard: shards.get(id),
      expected,
      attempts: attempts.map(({ status, duration, retry }) => ({ status, duration, retry })),
    })),
  };
}

function readInventory(directory, name) {
  const path = join(directory, name + ".json");
  if (statSync(path).size > limit) throw new Error("Inventory too large");
  return JSON.parse(readFileSync(path, "utf8"));
}

function main(directory) {
  const full = readInventory(directory, "full");
  const first = readInventory(directory, "shard-1");
  const second = readInventory(directory, "shard-2");
  const actual = [...first, ...second];
  const counts = verifyCollections(full, [first, second]);
  console.log(`Verified ${actual.length} sandbox cases across both shards.`);
  const verificationOutput = process.env.VERIFICATION_BROWSER_INVENTORY_PATH || "";
  if (process.env.GITHUB_ACTIONS !== "true") {
    if (verificationOutput) {
      throw new Error("Verification browser inventory requires GitHub Actions provenance");
    }
    return;
  }

  const git = (...args) => execFileSync("git", args, { encoding: "utf8" }).trim();
  const sha = git("rev-parse", "HEAD");
  const tree = git("rev-parse", "HEAD^{tree}");
  const workflowBlob = git("rev-parse", "HEAD:.github/workflows/ci.yml");
  const { GITHUB_SHA, GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT, ImageOS, ImageVersion } = process.env;
  if (sha !== GITHUB_SHA || !/^[1-9]\d*$/.test(GITHUB_RUN_ID)
    || !/^[1-9]\d*$/.test(GITHUB_RUN_ATTEMPT) || !/^[a-zA-Z0-9._-]{1,40}$/.test(ImageOS ?? "")
    || !/^[a-zA-Z0-9._-]{1,40}$/.test(ImageVersion ?? "")) {
    throw new Error("Missing or mismatched browser evidence provenance");
  }
  const npmLock = readFileSync("package-lock.json");
  const playwright = JSON.parse(readFileSync("node_modules/@playwright/test/package.json")).version;
  if (playwright !== JSON.parse(npmLock).packages["node_modules/@playwright/test"].version) {
    throw new Error("Playwright version differs from lockfile");
  }
  const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");
  const firstIds = new Set(first.map(({ id }) => id));
  const evidence = JSON.stringify({
    schema: 1,
    provenance: {
      sha, tree,
      workflowBlob,
      run: GITHUB_RUN_ID, attempt: GITHUB_RUN_ATTEMPT, imageOS: ImageOS, imageVersion: ImageVersion,
      playwright, node: process.version, arch: process.arch,
      npmLock: sha256(npmLock), pythonLock: sha256(readFileSync("uv.lock")),
    },
    counts,
    // Reconstruct the publication from approved fields only.
    cases: actual.map(({ id, project, file, expected, attempts }) => ({
      id, project, file, expected, shard: firstIds.has(id) ? 1 : 2,
      attempts: attempts.map(({ status, duration, retry }) => ({ status, duration, retry })),
    })),
  });
  if (Buffer.byteLength(evidence) > limit) throw new Error("Evidence too large");
  writeFileSync(join(directory, "profile.json"), evidence, { flag: "wx" });

  if (verificationOutput) {
    const key = readFileSync(join(directory, "identity-key"));
    const payload = JSON.stringify(buildVerificationInventory(full, [first, second], {
      regressions: projects.flatMap((project) => regressionIdentities(key, project)),
      target: sha,
      tree,
      ciBlob: workflowBlob,
      runId: GITHUB_RUN_ID,
      attempt: GITHUB_RUN_ATTEMPT,
    }));
    if (Buffer.byteLength(payload) > limit) throw new Error("Verification browser inventory too large");
    writeFileSync(verificationOutput, payload + "\n", { flag: "wx" });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    main(process.argv[2]);
  } catch {
    console.error("Sandbox browser evidence unavailable. See the collection and test step results.");
    process.exitCode = 1;
  }
}

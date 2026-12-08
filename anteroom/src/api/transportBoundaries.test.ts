import { describe, expect, it } from "vitest";

interface DirentLike {
  name: string;
  isDirectory(): boolean;
  isFile(): boolean;
}

interface NodeFs {
  readdirSync(dir: string, options: { withFileTypes: true }): DirentLike[];
  readFileSync(file: string, encoding: "utf8"): string;
}

interface NodePath {
  sep: string;
  dirname(p: string): string;
  join(...paths: string[]): string;
  relative(from: string, to: string): string;
  resolve(...paths: string[]): string;
}

interface NodeUrl {
  fileURLToPath(url: string): string;
}

async function loadNodeHelpers() {
  const fsMod = `node:${"fs"}`;
  const pathMod = `node:${"path"}`;
  const urlMod = `node:${"url"}`;
  const fs = (await import(/* @vite-ignore */ fsMod)) as NodeFs;
  const path = (await import(/* @vite-ignore */ pathMod)) as NodePath;
  const { fileURLToPath } = (await import(/* @vite-ignore */ urlMod)) as NodeUrl;
  const srcRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
  return { fs, path, srcRoot };
}

const ALLOWED_FETCH_FILES = new Set([
  "api/transport.ts",
  "api/client.ts",
  "api/databaseReachability.ts",
]);

function walkSourceFiles(fs: NodeFs, path: NodePath, dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...walkSourceFiles(fs, path, full));
    } else if (
      entry.isFile() &&
      /\.(ts|tsx)$/.test(entry.name) &&
      !/\.(test|spec)\.(ts|tsx)$/.test(entry.name) &&
      !entry.name.endsWith(".d.ts")
    ) {
      out.push(full);
    }
  }
  return out.sort();
}

describe("frontend transport and module graph boundaries", () => {
  it("bans raw fetch() calls outside src/api/transport.ts, client.ts, and databaseReachability.ts", async () => {
    const { fs, path, srcRoot } = await loadNodeHelpers();
    const violations: string[] = [];
    for (const file of walkSourceFiles(fs, path, srcRoot)) {
      const rel = path.relative(srcRoot, file).split(path.sep).join("/");
      if (ALLOWED_FETCH_FILES.has(rel)) continue;
      const lines = fs.readFileSync(file, "utf8").split("\n");
      lines.forEach((line: string, idx: number) => {
        const trimmed = line.trim();
        if (trimmed.startsWith("//") || trimmed.startsWith("*")) return;
        // Ignore callback parameters explicitly named `fetch` in generic query helpers.
        if (/\b(?:globalThis\.|window\.)?fetch\s*\(/.test(line) && !/\bawait\s+fetch\s*\(\s*signal\s*\)/.test(line)) {
          violations.push(`${rel}:${idx + 1}: ${trimmed}`);
        }
      });
    }
    expect(violations).toEqual([]);
  });

  it("has zero circular module imports in src/", async () => {
    const { fs, path, srcRoot } = await loadNodeHelpers();
    const files = walkSourceFiles(fs, path, srcRoot);
    const fileSet = new Set(files);
    const graph = new Map<string, string[]>();
    const importRe = /(?:import|export)\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?["'](\.[^"']+)["']/g;

    const resolveTarget = (fromFile: string, spec: string): string | null => {
      const base = path.resolve(path.dirname(fromFile), spec);
      for (const candidate of [
        base,
        `${base}.ts`,
        `${base}.tsx`,
        path.join(base, "index.ts"),
        path.join(base, "index.tsx"),
      ]) {
        if (fileSet.has(candidate)) return candidate;
      }
      return null;
    };

    for (const file of files) {
      const text = fs.readFileSync(file, "utf8");
      const deps: string[] = [];
      for (const match of text.matchAll(importRe)) {
        const target = resolveTarget(file, match[1]);
        if (target && target !== file) deps.push(target);
      }
      graph.set(file, [...new Set(deps)]);
    }

    let index = 0;
    const indices = new Map<string, number>();
    const lowlink = new Map<string, number>();
    const stack: string[] = [];
    const onStack = new Set<string>();
    const cycles: string[][] = [];

    const strongconnect = (v: string) => {
      indices.set(v, index);
      lowlink.set(v, index);
      index += 1;
      stack.push(v);
      onStack.add(v);
      for (const w of graph.get(v) ?? []) {
        if (!indices.has(w)) {
          strongconnect(w);
          lowlink.set(v, Math.min(lowlink.get(v)!, lowlink.get(w)!));
        } else if (onStack.has(w)) {
          lowlink.set(v, Math.min(lowlink.get(v)!, indices.get(w)!));
        }
      }
      if (lowlink.get(v) === indices.get(v)) {
        const comp: string[] = [];
        while (true) {
          const w = stack.pop()!;
          onStack.delete(w);
          comp.push(path.relative(srcRoot, w).split(path.sep).join("/"));
          if (w === v) break;
        }
        if (comp.length > 1) cycles.push(comp.sort());
      }
    };

    for (const file of files) {
      if (!indices.has(file)) strongconnect(file);
    }
    expect(cycles).toEqual([]);
  });

  it("enforces frontend layer boundaries across ui/, utils/, hooks/, and api/", async () => {
    const { fs, path, srcRoot } = await loadNodeHelpers();
    const files = walkSourceFiles(fs, path, srcRoot);
    const fileSet = new Set(files);
    const importRe = /(?:import|export)\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?["'](\.[^"']+)["']/g;

    const resolveRelTarget = (fromFile: string, spec: string): string | null => {
      const base = path.resolve(path.dirname(fromFile), spec);
      for (const candidate of [
        base,
        `${base}.ts`,
        `${base}.tsx`,
        path.join(base, "index.ts"),
        path.join(base, "index.tsx"),
      ]) {
        if (fileSet.has(candidate)) {
          return path.relative(srcRoot, candidate).split(path.sep).join("/");
        }
      }
      return null;
    };

    // Frozen legacy api/ -> components/ imports (shrink-only; never add new ones).
    const frozenApiToComponents = new Set([
      "api/itemDetailsEdits.ts -> components/itemDetailsData.ts",
      "api/itemDetailsEdits.ts -> components/itemLabels.ts",
      "api/listingEdits.ts -> components/nativeFieldCommit.ts",
      "api/listingEdits.ts -> components/nativeFormStability.ts",
      "api/listingForms.ts -> components/nativeFormStability.ts",
    ]);

    const violations: string[] = [];
    for (const file of files) {
      const relFrom = path.relative(srcRoot, file).split(path.sep).join("/");
      const text = fs.readFileSync(file, "utf8");
      for (const match of text.matchAll(importRe)) {
        const relTo = resolveRelTarget(file, match[1]);
        if (!relTo) continue;
        const edge = `${relFrom} -> ${relTo}`;

        // 1. UI primitives stay decoupled from app state, API transport, cloud shell, and feature components.
        if (relFrom.startsWith("components/ui/")) {
          const allowedUiTarget =
            relTo.startsWith("components/ui/") ||
            relTo.startsWith("utils/") ||
            relTo.startsWith("lib/") ||
            relTo.startsWith("styles/");
          if (
            relTo.startsWith("api/") ||
            relTo.startsWith("cloud/") ||
            relTo.startsWith("app/") ||
            (relTo.startsWith("components/") && !allowedUiTarget)
          ) {
            violations.push(`ui-primitive boundary: ${edge}`);
          }
        }

        // 2. Pure utils must not depend on components, app, cloud, or api.
        if (relFrom.startsWith("utils/")) {
          if (
            relTo.startsWith("components/") ||
            relTo.startsWith("app/") ||
            relTo.startsWith("cloud/") ||
            relTo.startsWith("api/")
          ) {
            violations.push(`utils purity boundary: ${edge}`);
          }
        }

        // 3. Hooks must not depend on app shell or cloud entrypoints.
        if (relFrom.startsWith("hooks/")) {
          if (relTo.startsWith("cloud/") || relTo.startsWith("app/")) {
            violations.push(`hooks boundary: ${edge}`);
          }
        }

        // 4. API layer must not depend on app/cloud, and api -> components may only shrink.
        if (relFrom.startsWith("api/")) {
          if (relTo.startsWith("cloud/") || relTo.startsWith("app/")) {
            violations.push(`api layer boundary: ${edge}`);
          } else if (relTo.startsWith("components/") && !frozenApiToComponents.has(edge)) {
            violations.push(`new api -> components import (move shared logic out of components/): ${edge}`);
          }
        }
      }
    }

    expect(violations).toEqual([]);
  });
});

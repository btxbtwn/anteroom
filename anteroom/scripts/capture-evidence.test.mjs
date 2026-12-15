import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

import { assertSafeSandboxUrl, FLOWS, parseArgs } from "./capture-evidence.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SCRIPT = path.join(__dirname, "capture-evidence.mjs");

describe("capture-evidence CLI", () => {
  it("parses flows, viewports, and --all", () => {
    const opts = parseArgs(["--all", "--viewports", "desktop", "--out", "/tmp/ev"]);
    expect(opts.flows).toEqual(Object.keys(FLOWS));
    expect(opts.viewports).toEqual(["desktop"]);
    expect(opts.out).toBe("/tmp/ev");
    expect(opts.failOnError).toBe(true);
  });

  it("rejects unknown flows and viewports", () => {
    expect(() => parseArgs(["--flows", "nonexistent"])).toThrow(/Unknown flow/);
    expect(() => parseArgs(["--viewports", "tablet"])).toThrow(/Unknown viewport/);
  });

  it("refuses live Anteroom ports by default", () => {
    expect(() => assertSafeSandboxUrl("http://127.0.0.1:4318")).toThrow(/Refusing to target port 4318/);
    expect(() => assertSafeSandboxUrl("http://127.0.0.1:5173")).toThrow(/Refusing to target port 5173/);
    expect(assertSafeSandboxUrl("http://127.0.0.1:5174")).toBe("http://127.0.0.1:5174/");
    expect(assertSafeSandboxUrl("http://127.0.0.1:5173", true)).toBe("http://127.0.0.1:5173/");
  });

  it("emits all documented flows via --list-flows --json", () => {
    const out = execFileSync(process.execPath, [SCRIPT, "--list-flows", "--json"], {
      encoding: "utf-8",
    });
    const parsed = JSON.parse(out);
    expect(parsed.flows.today).toBeDefined();
    expect(parsed.flows.inventory).toBeDefined();
    expect(parsed.flows.editor).toBeDefined();
    expect(parsed.viewports.desktop).toBeDefined();
    expect(parsed.viewports.phone).toBeDefined();
  });
});

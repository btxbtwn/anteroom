import { describe, expect, it } from "vitest";

interface NodeFs {
  readFileSync(file: string, encoding: "utf8"): string;
}

interface NodeUrl {
  fileURLToPath(url: string | URL): string;
}

async function readCloudMain(): Promise<string> {
  const fs = await import(/* @vite-ignore */ `node:${"fs"}`) as NodeFs;
  const nodeUrl = await import(/* @vite-ignore */ `node:${"url"}`) as NodeUrl;
  const mainPath = nodeUrl.fileURLToPath(new URL("./main.tsx", import.meta.url));
  return fs.readFileSync(mainPath, "utf8");
}

describe("hosted inventory view cleanup wiring", () => {
  it("clears view state on account switch and expired sessions", async () => {
    const main = await readCloudMain();
    expect(main).toContain("setInventoryViewScope(null);");
    expect(main).toContain("setInventoryViewScope(value?.user.id ?? null);");

    const switchStart = main.indexOf("if (previous && previous !== value?.user.id)");
    const replaceAt = main.indexOf("window.location.replace", switchStart);
    expect(switchStart).toBeGreaterThanOrEqual(0);
    expect(replaceAt).toBeGreaterThan(switchStart);
    const switchBranch = main.slice(switchStart, replaceAt);
    expect(switchBranch.match(/clearHostedInventoryView\(\)/g)?.length ?? 0).toBeGreaterThanOrEqual(2);

    const expiredStart = main.indexOf("if (!value && !resolved)");
    const resolvedAt = main.indexOf("resolved = true;", expiredStart);
    expect(expiredStart).toBeGreaterThanOrEqual(0);
    expect(main.slice(expiredStart, resolvedAt)).toContain("clearHostedInventoryView();");
  });
});

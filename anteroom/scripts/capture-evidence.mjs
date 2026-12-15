#!/usr/bin/env node
/**
 * Agent-drivable sandbox verification and evidence capture CLI.
 *
 * Connects to a running Anteroom sandbox (e.g. `./sandbox.sh` on 5174),
 * navigates named product flows at desktop (1440x900) and phone (390x844)
 * viewports, captures screenshots, and records console/page/network errors in
 * a machine-readable `evidence.json` report.
 *
 * Usage:
 *   node anteroom/scripts/capture-evidence.mjs --list-flows
 *   node anteroom/scripts/capture-evidence.mjs --url http://127.0.0.1:5174 --flows today,inventory,editor --out /tmp/evidence
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ANTEROOM_DIR = path.resolve(__dirname, "..");

export const DEFAULT_VIEWPORTS = {
  desktop: { width: 1440, height: 900 },
  phone: { width: 390, height: 844, isMobile: true, hasTouch: true },
};

export const FLOWS = {
  today: {
    label: "Today",
    description: "Home Command Center (activity summary, goals, Needs Attention).",
    navLabel: "Today",
  },
  inventory: {
    label: "Inventory",
    description: "Inventory table and filters.",
    navLabel: "Inventory",
  },
  editor: {
    label: "Listing Editor",
    description: "First seeded listing opened in the editor from Inventory.",
    navLabel: "Inventory",
    openFirstListing: true,
  },
  analytics: {
    label: "Analytics",
    description: "Sales, offers, and inventory analytics.",
    navLabel: "Analytics",
  },
  automations: {
    label: "Automations",
    description: "Auto-Relist, Scheduled Drafts, and sale automation controls.",
    navLabel: "Automations",
  },
  settings: {
    label: "Settings",
    description: "Connections, AI providers, and seller preferences.",
    navLabel: "Settings",
  },
  assistant: {
    label: "Assistant",
    description: "In-app seller assistant workspace.",
    navLabel: "Assistant",
  },
};

const REAL_SELLER_PORTS = new Set(["4318", "5173"]);

export function parseArgs(argv) {
  const opts = {
    url: process.env.ANTEROOM_SANDBOX_URL || "http://127.0.0.1:5174",
    flows: ["today", "inventory", "editor"],
    viewports: ["desktop", "phone"],
    out: path.join(process.env.TMPDIR || "/tmp", `anteroom-evidence-${Date.now()}`),
    listFlows: false,
    json: false,
    failOnError: true,
    allowNonSandbox: false,
    timeoutMs: 15_000,
  };

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--list-flows") {
      opts.listFlows = true;
    } else if (arg === "--json") {
      opts.json = true;
    } else if (arg === "--all") {
      opts.flows = Object.keys(FLOWS);
    } else if (arg === "--no-fail-on-error") {
      opts.failOnError = false;
    } else if (arg === "--allow-non-sandbox") {
      opts.allowNonSandbox = true;
    } else if (arg === "--url") {
      opts.url = argv[++i];
    } else if (arg === "--flows") {
      opts.flows = (argv[++i] || "")
        .split(",")
        .map((s) => s.trim().toLowerCase())
        .filter(Boolean);
    } else if (arg === "--viewports") {
      opts.viewports = (argv[++i] || "")
        .split(",")
        .map((s) => s.trim().toLowerCase())
        .filter(Boolean);
    } else if (arg === "--out") {
      opts.out = argv[++i];
    } else if (arg === "--timeout-ms") {
      opts.timeoutMs = Number(argv[++i]);
    } else if (arg === "--help" || arg === "-h") {
      opts.help = true;
    } else {
      throw new Error(`Unknown argument: ${arg}`);
    }
  }

  for (const flow of opts.flows) {
    if (!FLOWS[flow]) {
      throw new Error(`Unknown flow "${flow}". Available: ${Object.keys(FLOWS).join(", ")}`);
    }
  }
  for (const vp of opts.viewports) {
    if (!DEFAULT_VIEWPORTS[vp]) {
      throw new Error(`Unknown viewport "${vp}". Available: ${Object.keys(DEFAULT_VIEWPORTS).join(", ")}`);
    }
  }
  if (!Number.isFinite(opts.timeoutMs) || opts.timeoutMs <= 0) {
    throw new Error(`Invalid --timeout-ms: ${opts.timeoutMs}`);
  }
  return opts;
}

export function assertSafeSandboxUrl(rawUrl, allowNonSandbox = false) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new Error(`Invalid --url: ${rawUrl}`);
  }
  if (!allowNonSandbox && REAL_SELLER_PORTS.has(parsed.port)) {
    throw new Error(
      `Refusing to target port ${parsed.port} (live Anteroom port). ` +
        "Start ./sandbox.sh (5174) or pass --allow-non-sandbox explicitly.",
    );
  }
  return parsed.toString();
}

async function navigateToFlow(page, flowKey, isPhone, timeoutMs) {
  const flow = FLOWS[flowKey];
  if (isPhone) {
    const openNav = page.getByRole("button", { name: "Open navigation" });
    if (await openNav.isVisible({ timeout: 3_000 }).catch(() => false)) {
      await openNav.click();
    }
  }

  const navButton = page.getByRole("button", { name: flow.navLabel, exact: true }).first();
  await navButton.waitFor({ state: "visible", timeout: timeoutMs });
  await navButton.click();
  await page.waitForLoadState("networkidle", { timeout: timeoutMs }).catch(() => {});

  if (flow.openFirstListing) {
    const row = page
      .locator(
        "[role='table'][aria-label='Inventory'] [role='row'][data-index] [role='rowheader'] button, " +
          "[role='list'][aria-label='Inventory'] [role='listitem'][data-index] button",
      )
      .first();
    await row.waitFor({ state: "visible", timeout: timeoutMs });
    await row.click();
    await page.waitForLoadState("networkidle", { timeout: timeoutMs }).catch(() => {});
  }
}

async function runCapture(opts) {
  const targetUrl = assertSafeSandboxUrl(opts.url, opts.allowNonSandbox);
  fs.mkdirSync(opts.out, { recursive: true });

  const require = createRequire(path.join(ANTEROOM_DIR, "package.json"));
  const { chromium } = require("playwright");

  const browser = await chromium.launch({ headless: true });
  const results = [];
  let totalErrors = 0;

  try {
    for (const vpName of opts.viewports) {
      const vp = DEFAULT_VIEWPORTS[vpName];
      const context = await browser.newContext({
        viewport: { width: vp.width, height: vp.height },
        isMobile: Boolean(vp.isMobile),
        hasTouch: Boolean(vp.hasTouch),
      });
      const page = await context.newPage();
      const consoleErrors = [];
      const pageErrors = [];
      const failedRequests = [];

      page.on("console", (msg) => {
        if (msg.type() === "error") consoleErrors.push(msg.text());
      });
      page.on("pageerror", (err) => {
        pageErrors.push(String(err));
      });
      page.on("response", (res) => {
        if (res.status() >= 400 && !res.url().endsWith("/favicon.ico")) {
          failedRequests.push({ status: res.status(), url: res.url() });
        }
      });

      await page.goto(targetUrl, { waitUntil: "domcontentloaded", timeout: opts.timeoutMs });
      await page.waitForLoadState("networkidle", { timeout: opts.timeoutMs }).catch(() => {});

      let cursorConsole = 0;
      let cursorPage = 0;
      let cursorFailed = 0;

      for (const flowKey of opts.flows) {
        const startConsole = cursorConsole;
        const startPage = cursorPage;
        const startFailed = cursorFailed;
        const startedAt = Date.now();
        let errorMessage = null;

        try {
          await navigateToFlow(page, flowKey, vpName === "phone", opts.timeoutMs);
        } catch (err) {
          errorMessage = err instanceof Error ? err.message : String(err);
        }

        const screenshotPath = path.join(opts.out, `${flowKey}-${vpName}.png`);
        await page.screenshot({ path: screenshotPath, fullPage: false });

        const stepConsole = consoleErrors.slice(startConsole);
        const stepPage = pageErrors.slice(startPage);
        const stepFailed = failedRequests.slice(startFailed);
        cursorConsole = consoleErrors.length;
        cursorPage = pageErrors.length;
        cursorFailed = failedRequests.length;
        const stepErrorCount =
          (errorMessage ? 1 : 0) + stepConsole.length + stepPage.length + stepFailed.length;
        totalErrors += stepErrorCount;

        results.push({
          flow: flowKey,
          viewport: vpName,
          url: page.url(),
          elapsedMs: Date.now() - startedAt,
          screenshot: screenshotPath,
          navigationError: errorMessage,
          consoleErrors: stepConsole,
          pageErrors: stepPage,
          failedRequests: stepFailed,
        });
      }

      await context.close();
    }
  } finally {
    await browser.close();
  }

  const report = {
    generatedAt: new Date().toISOString(),
    targetUrl,
    flows: opts.flows,
    viewports: opts.viewports,
    totalErrors,
    results,
  };
  const reportPath = path.join(opts.out, "evidence.json");
  fs.writeFileSync(reportPath, `${JSON.stringify(report, null, 2)}\n`, "utf-8");

  if (opts.json) {
    console.log(JSON.stringify(report, null, 2));
  } else {
    console.log(`Captured ${results.length} evidence snapshot(s) to ${opts.out}`);
    for (const r of results) {
      const status =
        r.navigationError || r.consoleErrors.length || r.pageErrors.length || r.failedRequests.length
          ? "ERROR"
          : "OK";
      console.log(`  [${status}] ${r.flow} (${r.viewport}) -> ${r.screenshot} (${r.elapsedMs}ms)`);
    }
    console.log(`Report: ${reportPath}`);
  }

  if (opts.failOnError && totalErrors > 0) {
    process.exitCode = 1;
  }
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.help) {
    console.log(
      "Usage: node anteroom/scripts/capture-evidence.mjs [--list-flows] [--url URL] [--flows a,b] [--all] [--viewports desktop,phone] [--out DIR] [--json]",
    );
    return;
  }
  if (opts.listFlows) {
    if (opts.json) {
      console.log(JSON.stringify({ flows: FLOWS, viewports: DEFAULT_VIEWPORTS }, null, 2));
    } else {
      console.log("Available sandbox verification flows:");
      for (const [key, meta] of Object.entries(FLOWS)) {
        console.log(`  ${key.padEnd(13)} ${meta.description}`);
      }
    }
    return;
  }
  await runCapture(opts);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((err) => {
    console.error(err instanceof Error ? err.message : String(err));
    process.exit(1);
  });
}

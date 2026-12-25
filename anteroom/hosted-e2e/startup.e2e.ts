import { test, expect } from "@playwright/test";

test.setTimeout(60_000);

// Vite serves the source entry in development and a hashed ES module in preview.
const applicationEntry = (url: URL) => url.pathname === "/src/cloud/main.tsx"
  || /^\/assets\/cloud-[\w-]+\.js$/.test(url.pathname);

for (const theme of ["light", "dark"]) {
  test(`startup is visible before JavaScript loads in ${theme} mode`, async ({ page }, info) => {
    if (info.project.name === "desktop") await page.setViewportSize({ width: 1440, height: 900 });
    await page.addInitScript(value => localStorage.setItem("anteroom:theme", value), theme);
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    await page.route(applicationEntry, async route => { await gate; await route.continue(); });
    try {
      await page.goto("/?sign-in", { waitUntil: "commit" });
      await expect(page.getByRole("heading", { name: "Anteroom", exact: true })).toBeVisible();
      await expect(page.getByRole("status")).toHaveText("Getting things ready…");
      await expect(page.locator("html")).toHaveClass(theme === "dark" ? "dark" : "");
      const screen = page.getByRole("main");
      await expect(screen).toHaveCSS("height", `${page.viewportSize()!.height}px`);
      await page.screenshot({ path: info.outputPath(`startup-${theme}.png`) });
    } finally { release(); }
    await expect(page.getByLabel("Email address")).toBeVisible({ timeout: 30_000 });
  });
}

test("a failed application download shows how to reload before React starts", async ({ page }, info) => {
  await page.route(applicationEntry, route => route.abort("failed"), { times: 1 });
  await page.goto("/?sign-in");
  await expect(page.getByRole("alert")).toHaveText("Could not load Anteroom. Reload to try again.");
  await expect(page.locator(".startup-spinner")).toBeHidden();
  const reload = page.getByRole("button", { name: "Reload Anteroom" });
  await expect(reload).toBeVisible();
  await page.screenshot({ path: info.outputPath("startup-download-failed.png") });
  await reload.click();
  await expect(page.getByLabel("Email address")).toBeVisible();
});

test("a slow application download offers a reload while the browser waits", async ({ page }) => {
  await page.clock.install();
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  await page.route(applicationEntry, async route => { await gate; await route.continue(); });
  try {
    await page.goto("/?sign-in", { waitUntil: "commit" });
    await expect(page.getByRole("status")).toHaveText("Getting things ready…");
    await page.clock.fastForward(10_000);
    await expect(page.getByRole("status")).toContainText("Taking longer than usual");
    await expect(page.getByRole("button", { name: "Reload Anteroom" })).toBeVisible();
  } finally { release(); }
  await expect(page.getByLabel("Email address")).toBeVisible();
});

test("workspace startup supports a slow response, reload and an actionable error", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/?sign-in");
  let fail = false;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/runtime", async route => {
    if (!fail) { await gate; await route.continue(); }
    else await route.fulfill({ status: 503, json: { detail: "Unavailable" } });
  });
  await page.getByLabel("Email address").fill("alice@sandbox.test");
  await page.getByLabel("Password").fill("sandbox");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  // The database banner keeps its own (empty) live region mounted beside the startup screen.
  const startupStatus = page.getByRole("main", { name: "Opening Anteroom" }).getByRole("status");
  try {
    await expect(startupStatus).toHaveText("Getting things ready…");
    await expect(page.getByRole("button", { name: "Reload Anteroom" })).toHaveCount(0);
    await expect(page.locator(".startup-spinner")).toHaveCSS("animation-name", "none");
    await expect(startupStatus).toContainText("Taking longer than usual", { timeout: 15_000 });
    fail = true;
    await page.getByRole("button", { name: "Reload Anteroom" }).click();
    await expect(page.getByRole("alert")).toContainText("Could not open your workspace");
    await expect(page.locator(".startup-spinner")).toHaveCount(0);
    fail = false;
    release();
    await page.getByRole("button", { name: "Reload Anteroom" }).click();
    await expect(page.getByRole("heading", { name: "Anteroom", exact: true })).toHaveCount(0, { timeout: 20_000 });
    await expect(page.getByRole("button", { name: "Account", exact: true })).toBeVisible();
  } finally { release(); }
});

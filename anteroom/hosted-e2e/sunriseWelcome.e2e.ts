import { expect, test, type Page } from "@playwright/test";

test.use({ storageState: { cookies: [], origins: [] } });

async function signIn(page: Page, account: "alice" | "bob", path = "/?sign-in&name=Wrong") {
  await page.goto(path);
  await page.getByLabel("Email address").fill(`${account}@sandbox.test`);
  await page.getByLabel("Password", { exact: true }).fill("sandbox");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

test("the welcome uses the signed-in account's name and can be skipped", async ({ page }, info) => {
  await signIn(page, "alice");
  const welcome = page.getByRole("heading", { name: "What should we start with today, Alice?" });
  await expect(welcome).toBeVisible();
  await expect(page.getByRole("group", { name: "Workspace shortcuts" }).getByRole("button")).toHaveText([
    "Inventory", "Create draft", "Analytics", "Settings",
  ]);
  await page.screenshot({ path: info.outputPath("welcome.png"), animations: "disabled" });
  await page.getByRole("button", { name: "Continue to Today" }).click();
  await expect(welcome).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole("button", { name: "Account", exact: true })).toBeVisible();
  await expect(welcome).toHaveCount(0);

  await page.getByRole("button", { name: "Account", exact: true }).click();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByLabel("Email address")).toBeVisible();
  await signIn(page, "bob");
  await expect(page.getByRole("heading", { name: "What should we start with today?" })).toBeVisible();
  await expect(welcome).toHaveCount(0);
});

test("an existing account can save a display name", async ({ page }) => {
  test.setTimeout(60_000);
  await signIn(page, "bob");
  await page.getByRole("button", { name: "Continue to Today" }).click();
  await page.getByRole("button", { name: "Account", exact: true }).click();
  const name = page.getByLabel("Display name");
  await name.fill("Bobby");
  await page.getByRole("button", { name: "Save name" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Display name saved." })).toBeVisible({ timeout: 20_000 });
  try {
    await page.goto("/?welcome=sunrise");
    await expect(page.getByRole("heading", { name: "What should we start with today, Bobby?" })).toBeVisible();
  } finally {
    await page.getByRole("button", { name: "Continue to Today" }).click();
    await page.getByRole("button", { name: "Account", exact: true }).click();
    await page.getByLabel("Display name").clear();
    await page.getByRole("button", { name: "Save name" }).click();
    await expect(page.getByRole("status").filter({ hasText: "Display name saved." })).toBeVisible({ timeout: 20_000 });
  }
});

test("a listing link opens the workspace before the first welcome", async ({ page }) => {
  await signIn(page, "alice", "/?listing=missing");
  await expect(page.getByRole("button", { name: "Account", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: /What should we start with today/ })).toHaveCount(0);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "What should we start with today, Alice?" })).toBeVisible();
});

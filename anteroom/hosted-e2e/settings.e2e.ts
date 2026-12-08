import { test, expect } from "@playwright/test";

test("the web offers Experimental without Use Vendoo and finds Jev in settings search", async ({ page }, info) => {
  await page.goto("/?sign-in");
  await page.getByLabel("Email address").fill("alice@sandbox.test");
  await page.getByLabel("Password").fill("sandbox");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  if (info.project.name === "phone") await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: "Experimental", exact: true }).click();
  await expect(page.getByRole("switch", { name: "Use Vendoo" })).toHaveCount(0);
  await expect(page.getByRole("switch", { name: "Check draft fields with Jev" })).toBeEnabled();
  await expect(page.getByRole("switch", { name: "Hosted marketplace browser" })).toHaveCount(0);
  if (info.project.name === "phone") await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("combobox", { name: "Search settings" }).fill("vendoo");
  await expect(page.getByRole("option", { name: /Use Vendoo/i })).toHaveCount(0);
  for (const [query, name, id] of [
    ["draft fields with jev", "Check draft fields with Jev Experimental", "jev-field-review"],
  ]) {
    await page.getByRole("combobox", { name: "Search settings" }).fill(query);
    await page.getByRole("option", { name }).click();
    await expect(page.locator(`#${id}`)).toBeFocused();
  }
});

test("on the web, Settings → Connections shows the marketplace accounts", async ({ page }, info) => {
  test.skip(info.project.name === "phone", "The settings sidebar is the desktop layout");
  await page.goto("/?sign-in");
  await page.getByLabel("Email address").fill("alice@sandbox.test");
  await page.getByLabel("Password").fill("sandbox");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const sections = page.getByRole("navigation", { name: "Settings sections" });
  await sections.getByRole("button", { name: "Connections" }).click();
  // It used to fall back to the AI provider settings.
  await expect(page.getByRole("heading", { name: "Accounts" })).toBeVisible();
  await expect(page.getByText("eBay").first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Listing AI" })).toHaveCount(0);
  // Chrome's marketplace sign-ins are read through this seller's tab; none is connected in the sandbox.
  for (const name of ["Poshmark", "Mercari", "Depop"]) {
    await expect(page.locator(`#chrome-${name.toLowerCase()}`)).toContainText("Connect Chrome first");
  }
  await expect(page.getByText("Open Anteroom in Chrome on your computer and connect Chrome first.")).toBeVisible();
  await page.locator("#chrome-poshmark").scrollIntoViewIfNeeded();
  await page.screenshot({ path: "e2e/results/hosted/connections-desktop.png" });
});

test("seller email settings are opt-in and previews reflect unsaved appearance", async ({ page }, info) => {
  await page.goto("/?sign-in");
  await page.getByLabel("Email address").fill("alice@sandbox.test");
  await page.getByLabel("Password").fill("sandbox");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  if (info.project.name === "phone") await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: "Notifications" }).click();

  const optIn = page.getByRole("switch", { name: "Email alerts", exact: true });
  const sold = page.getByLabel("Item sold delivery");
  const format = page.getByLabel("Email format");
  const save = page.getByRole("button", { name: "Save preferences" });
  await expect(optIn).not.toBeChecked();
  await expect(page.getByRole("button", { name: "Send test email" })).toBeDisabled();
  await expect(page.frameLocator("iframe[title='Email preview']").getByText("Vintage denim jacket")).toBeVisible();

  await optIn.click();
  await sold.click();
  await page.getByRole("option", { name: "Instant", exact: true }).click();
  await format.click();
  await page.getByRole("option", { name: "Plain text", exact: true }).click();
  await expect(page.locator("pre")).toContainText("Vintage denim jacket");
  await expect(page.locator("iframe[title='Email preview']")).toHaveCount(0);
  await save.click();
  await expect(page.getByText("Preferences saved.")).toBeVisible();

  await page.goto("/?settings=notifications");
  await expect(optIn).toBeChecked();
  await expect(sold).toHaveText("Instant");
  await expect(format).toHaveText("Plain text");
  await page.screenshot({ path: `e2e/results/hosted/notifications-${info.project.name}.png` });

  await format.click();
  await page.getByRole("option", { name: "HTML", exact: true }).click();
  await expect(page.frameLocator("iframe[title='Email preview']").getByText("Vintage denim jacket")).toBeVisible();
  await page.locator("iframe[title='Email preview']").screenshot({
    path: `e2e/results/hosted/notifications-preview-${info.project.name}.png`,
  });

  await optIn.click();
  await sold.click();
  await page.getByRole("option", { name: "Off", exact: true }).click();
  await save.click();
  await expect(page.getByText("Preferences saved.")).toBeVisible();
});

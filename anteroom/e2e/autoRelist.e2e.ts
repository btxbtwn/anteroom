import { expect, test } from "./fixtures";

test("auto-relist recovers from a failed load and distinguishes a saved rule from a pause", async ({ page, phone }, info) => {
  let fail = true;
  let release: () => void = () => {};
  const delay = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/automations/auto-relist", async (route) => {
    await delay;
    if (fail) await route.fulfill({ status: 500, json: { detail: "Could not load settings" } });
    else {
      const response = await route.fetch();
      const { rules } = await response.json();
      await route.fulfill({
        response,
        json: { rules: rules.map((rule: { marketplace: string }) =>
          rule.marketplace === "mercari"
            ? { ...rule, enabled: true, paused_reason: "Mercari is temporarily unavailable. Anteroom leaves Mercari listings up." }
            : rule) },
      });
    }
  });
  await page.route("**/api/automations/auto-relist/logs?*", (route) => route.fulfill({
    json: { logs: [{
      id: "relist-1", title: "Sample jacket", marketplace: "poshmark",
      status: "down_needs_relist",
    }] },
  }));
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  if (phone) await page.getByRole("button", { name: "Open navigation" }).first().click();
  await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Automations", exact: true }).click();
  const section = page.getByRole("region", { name: "Auto-relist and eBay auto-recreate" });
  try {
    await expect(section.getByRole("status", { name: "Loading Auto-Relist settings" })).toBeVisible();
  } finally {
    release();
  }
  const retry = section.getByRole("button", { name: "Retry" });
  await expect(retry).toBeVisible({ timeout: 15_000 });
  fail = false;
  await retry.click();
  await expect(section.getByRole("switch")).toHaveCount(5);
  await expect(section.getByRole("switch", { name: "Spread auto-relists across cadence" })).not.toBeChecked();
  await expect(section.getByText("Paused", { exact: true })).toBeVisible();
  await expect(section.getByText(/Anteroom leaves Mercari listings up/)).toBeVisible();
  await expect(section.getByRole("switch", { name: "Resume Mercari Auto-Relist when available" })).toBeChecked();
  await expect(section.getByRole("switch", { name: "Enable auto-relist for Mercari" })).toHaveCount(0);
  const activity = section.getByRole("button", { name: "Auto-relist log (1)" });
  await activity.click();
  await expect(section.getByText("Old listing removed. Needs relisting.")).toBeVisible();
  await activity.click();

  const poshmark = section.getByRole("switch", { name: /Poshmark/ });
  await expect(poshmark).not.toBeChecked();
  await poshmark.click();
  const confirmation = page.getByRole("alertdialog");
  await expect(confirmation.getByText(/ends any open offers/)).toBeVisible();
  await confirmation.getByRole("button", { name: "Cancel" }).click();
  await expect(poshmark).not.toBeChecked();

  await section.getByRole("button", { name: "Configure" }).nth(2).click();
  const conditions = section.getByRole("combobox", { name: "Conditions" });
  await conditions.press("ArrowDown");
  const firstCondition = page.getByRole("option").first();
  await expect(firstCondition).toBeVisible();
  const condition = (await firstCondition.innerText()).replace(/^○\s*/, "");
  await firstCondition.click();
  await expect(section.getByRole("button", { name: `Remove ${condition}` })).toBeVisible();
  await page.keyboard.press("Escape");
  const labels = section.getByRole("combobox", { name: "Labels" });
  await labels.fill("Winter");
  await page.getByRole("option", { name: /Winter/ }).click();
  await expect(section.getByRole("button", { name: "Remove Winter" })).toBeVisible();
  await labels.press("Escape");
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    if (colorScheme === "dark") await expect(page.locator("html")).toHaveClass(/\bdark\b/);
    const path = info.outputPath(`auto-relist-${colorScheme}.png`);
    if (phone) {
      await section.getByText("Paused", { exact: true }).evaluate((badge) => badge.scrollIntoView({ block: "center" }));
      await page.screenshot({ path });
    } else {
      await section.screenshot({ path });
    }
  }
});

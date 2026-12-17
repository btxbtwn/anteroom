import { expect, test } from "./fixtures";

test("refresh at the price floor respects limits and asks before one extra cycle", async ({ page, phone }, info) => {
  const endpoint = "**/api/automations/auto-relist";
  const rule = {
    marketplace: "poshmark", enabled: true, min_age_days: 30, daily_cap: 3, relisted_today: 0,
    price_adjust_mode: "percent", price_adjust_value: 5, price_floor: null, filters: {},
    refresh_enabled: false, replace_locked_copy: true, max_refresh_cycles: 1, max_regenerations_per_day: 1,
  };
  const cadence = {
    enabled: false, preparation_daily_cap: 10, timezone: "America/Chicago", weekdays: [1, 3],
    window_start: "10:00", window_end: "16:00", start_next_day: false,
  };
  let extra = false;
  let retried = false;
  await page.route(endpoint, (route) => route.fulfill({ json: { rules: [rule] } }));
  await page.route(endpoint + "/poshmark", (route) => {
    Object.assign(rule, route.request().postDataJSON());
    return route.fulfill({ json: rule });
  });
  await page.route(endpoint + "/cadence*", (route) => {
    if (route.request().method() === "PUT") Object.assign(cadence, route.request().postDataJSON());
    return route.fulfill({ json: cadence });
  });
  await page.route(endpoint + "/refreshes", (route) => route.fulfill({ json: { items: [{
    id: "job", conversation_id: "sample", title: "Linen chore coat", marketplace: "poshmark",
    status: extra ? "queued" : "review_needed", cycles: 1, reason: extra ? null : "cycle_cap_reached",
  }, {
    id: "retry", conversation_id: "second", title: "Denim overshirt", marketplace: "poshmark",
    status: retried ? "queued" : "review_needed", cycles: 0, reason: retried ? null : "comps_unavailable",
  }] } }));
  await page.route(endpoint + "/refreshes/retry/extra-cycle", (route) => {
    expect(route.request().postDataJSON()).toEqual({ confirm: true });
    retried = true;
    return route.fulfill({ json: { ok: true } });
  });
  await page.route(endpoint + "/refreshes/job/extra-cycle", (route) => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().postDataJSON()).toEqual({ confirm: true });
    extra = true;
    return route.fulfill({ json: { ok: true } });
  });
  await page.goto("/");
  if (phone) await page.getByRole("button", { name: "Open navigation" }).first().click();
  await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Automations", exact: true }).click();
  const section = page.getByRole("region", { name: "Auto-relist and eBay auto-recreate" });
  await section.getByRole("button", { name: "Edit limit" }).click();
  await section.getByLabel("Preparations per day").fill("8");
  await section.getByRole("button", { name: "Save limit" }).click();
  await expect(section.getByText("Daily preparation limit saved.")).toBeVisible();
  expect(cadence).toMatchObject({ enabled: false, preparation_daily_cap: 8, weekdays: [1, 3], timezone: "America/Chicago" });
  await section.getByRole("button", { name: "Configure" }).click();
  const refresh = section.getByRole("switch", { name: "Regenerate before relisting" });
  await expect(refresh).not.toBeChecked();
  await expect(refresh).toBeDisabled();
  await section.getByLabel(/Price floor/).fill("20");
  await refresh.click();
  const replace = section.getByRole("switch", { name: /Replace locked/ });
  await expect(replace).toBeChecked();
  await replace.click();
  const save = section.getByRole("button", { name: "Save settings" });
  const cycles = section.getByLabel(/Cycles per listing/);
  await cycles.fill("4");
  await expect(save).toBeDisabled();
  await cycles.fill("2");
  await section.getByLabel("Regenerations per day").fill("4");
  await expect(save).toBeDisabled();
  await section.getByLabel("Regenerations per day").fill("3");
  await refresh.evaluate((el) => el.scrollIntoView({ block: "center" }));
  await page.screenshot({ path: info.outputPath("refresh-settings.png") });
  await save.click();
  await expect(section.getByText(/Refresh at floor/)).toBeVisible();
  expect(rule).toMatchObject({ refresh_enabled: true, replace_locked_copy: false, max_refresh_cycles: 2, max_regenerations_per_day: 3 });
  const more = section.getByRole("button", { name: "Run one more refresh" });
  await more.evaluate((el) => el.scrollIntoView({ block: "center" }));
  await page.screenshot({ path: info.outputPath("refresh-review.png") });
  await more.click();
  const dialog = page.getByRole("alertdialog");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  expect(extra).toBe(false);
  await more.click();
  await dialog.getByRole("button", { name: "Run one more refresh" }).click();
  await expect(section.getByText(/Waiting to refresh/)).toBeVisible();
  await expect(more).toHaveCount(0);
  await section.getByRole("button", { name: "Retry preparation" }).click();
  await dialog.getByRole("button", { name: "Retry preparation" }).click();
  await expect(section.getByText(/Waiting to refresh/)).toHaveCount(2);
});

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

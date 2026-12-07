import { createListing, expect, test } from "./fixtures";

test.use({ locale: "en-US", timezoneId: "America/Chicago" });

test("configure relist cadence, view scheduled relists spread across the day, and skip with reflow", async ({ page, phone, request }, info) => {
  const scheduledItems = [
    {
      id: "sched-1",
      conversation_id: "conv-relist-1",
      title: "Patagonia Synchilla Fleece Jacket",
      marketplace: "poshmark",
      listing_id: "5f0000000000000000000901",
      scheduled_for: "2026-12-08T15:00:00Z",
      queue_position: 1,
      price: 60,
      proposed_price: 54,
    },
    {
      id: "sched-2",
      conversation_id: "conv-relist-2",
      title: "Vintage Levi's 501 Denim Jeans",
      marketplace: "poshmark",
      listing_id: "5f0000000000000000000902",
      scheduled_for: "2026-12-08T19:00:00Z",
      queue_position: 2,
      price: 45,
      proposed_price: 40,
    },
    {
      id: "sched-3",
      conversation_id: "conv-relist-3",
      title: "Carhartt Canvas Chore Coat",
      marketplace: "depop",
      listing_id: "depop-903",
      scheduled_for: "2026-12-08T23:00:00Z",
      queue_position: 3,
      price: 80,
      proposed_price: 80,
    },
  ];
  let currentScheduled = [...scheduledItems];
  let cadenceState = {
    configured: false,
    enabled: false,
    window_start: "09:00",
    window_end: "17:00",
    weekdays: [0, 1, 2, 3, 4, 5, 6],
    timezone: "America/Chicago",
    start_next_day: false,
    next_slots: ["2026-12-08T15:00:00Z", "2026-12-08T19:00:00Z", "2026-12-08T23:00:00Z"],
    scheduled_count: 0,
    next_scheduled_at: null as string | null,
  };

  await page.route("**/api/automations/auto-relist/cadence*", async (route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON() as {
        enabled: boolean;
        window_start: string;
        window_end: string;
        weekdays: number[];
        timezone: string;
        start_next_day: boolean;
      };
      cadenceState = {
        ...cadenceState,
        configured: true,
        enabled: body.enabled,
        window_start: body.window_start,
        window_end: body.window_end,
        weekdays: body.weekdays,
        timezone: body.timezone,
        start_next_day: body.start_next_day,
        scheduled_count: body.enabled ? currentScheduled.length : 0,
        next_scheduled_at: body.enabled && currentScheduled[0] ? currentScheduled[0].scheduled_for : null,
      };
      await route.fulfill({ json: { ...cadenceState, reflowed_count: 0 } });
      return;
    }
    await route.fulfill({ json: cadenceState });
  });

  await page.route("**/api/automations/auto-relist/scheduled**", async (route) => {
    if (route.request().method() === "DELETE") {
      const id = route.request().url().split("/").pop() ?? "";
      currentScheduled = currentScheduled.filter((item) => item.id !== id).map((item, idx) => ({
        ...item,
        scheduled_for: scheduledItems[idx].scheduled_for,
        queue_position: idx + 1,
      }));
      cadenceState = {
        ...cadenceState,
        scheduled_count: currentScheduled.length,
        next_scheduled_at: currentScheduled[0]?.scheduled_for ?? null,
      };
      await route.fulfill({ json: { ok: true, id, marketplace: "poshmark", reflowed_count: currentScheduled.length } });
      return;
    }
    await route.fulfill({ json: { scheduled: cadenceState.enabled ? currentScheduled : [] } });
  });

  await page.route("**/api/automations/auto-relist", async (route) => {
    const response = await route.fetch();
    const { rules } = await response.json();
    await route.fulfill({
      response,
      json: {
        rules: rules.map((rule: { marketplace: string }) =>
          rule.marketplace === "poshmark"
            ? {
                ...rule,
                enabled: true,
                daily_cap: 10,
                price_adjust_mode: "percent",
                price_adjust_value: 10,
                scheduled_count: cadenceState.enabled ? currentScheduled.filter((i) => i.marketplace === "poshmark").length : 0,
              }
            : rule,
        ),
      },
    });
  });

  // Real backend validation smoke check on the live API too.
  const id = await createListing(request, "Cadence Relist API Check");
  try {
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/");
    if (phone) await page.getByRole("button", { name: "Open navigation" }).first().click();
    await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Automations", exact: true }).click();

    const section = page.getByRole("region", { name: "Auto-relist and eBay auto-recreate" });
    await expect(section.getByText("Relist cadence", { exact: true })).toBeVisible();
    await section.getByRole("button", { name: "Edit cadence" }).click();
    await section.getByLabel("Relist cadence window start").fill("10:00");
    await section.getByLabel("Relist cadence window end").fill("18:00");
    await section.getByRole("button", { name: "Save cadence" }).click();

    await expect(section.getByText(/10:00 AM–6:00 PM · Every day · Includes today/)).toBeVisible();
    await expect(section.getByText("Scheduled relists (3)")).toBeVisible();
    await expect(section.getByText("Patagonia Synchilla Fleece Jacket")).toBeVisible();
    await expect(section.getByText("$60 → $54")).toBeVisible();

    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      if (colorScheme === "dark") await expect(page.locator("html")).toHaveClass(/\bdark\b/);
      const path = info.outputPath(`relist-cadence-${colorScheme}.png`);
      if (phone) {
        await section.getByText("Relist cadence", { exact: true }).evaluate((el) => el.scrollIntoView({ block: "start" }));
        await page.screenshot({ path, animations: "disabled" });
      } else {
        await section.screenshot({ path, animations: "disabled" });
      }
    }

    await section.locator("li").filter({ hasText: "Patagonia Synchilla Fleece Jacket" }).getByRole("button", { name: "Skip", exact: true }).click();
    await expect(section.getByText(/Relist skipped for 24 hours/)).toBeVisible();
    await expect(section.getByText("Scheduled relists (2)")).toBeVisible();
    await expect(section.getByText("Patagonia Synchilla Fleece Jacket")).toHaveCount(0);
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

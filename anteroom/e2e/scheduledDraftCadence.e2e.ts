import { createListing, expect, test } from "./fixtures";

test.use({ locale: "en-US", timezoneId: "America/Chicago" });

async function saveValidDraft(request: Parameters<typeof createListing>[0], id: string, title: string, sku: string) {
  const saved = await request.put(`/api/conversations/${id}/listing`, {
    data: {
      expected_revision_id: "",
      listing: {
        title,
        description: "Warm heather gray fleece jacket in great pre-owned condition.\n\nFlaws: None\nMeasurements: Chest 22 in, Length 28 in",
        brand: "Patagonia",
        category_path: "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
        condition: "Good",
        price: 58,
        quantity: 1,
        sku,
        size: "L",
        color: "Gray",
        weight_lb: 1,
        weight_oz: 4,
        package_dimensions_in: "13x10x3",
        ebay_specifics: {
          brand: "Patagonia",
          department: "Women",
          size: "L",
          sizeType: "Regular",
          style: "Straight",
          color: "Gray",
          type: "Jeans",
        },
        depop_specifics: {
          source: ["Preloved"],
          age: "Modern",
          style: ["Casual"],
          parcelSize: "Medium",
          occasion: ["Casual"],
        },
        etsy_specifics: {
          who_made: "someone_else",
          what_is: "finished_product",
          when_made: "2020_2026",
        },
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBe(true);
}

test("configure publishing cadence, queue drafts, and auto-reflow on unschedule", async ({ page, phone, request }, info) => {
  const drafts = [
    { title: "Patagonia L Vintage Fleece One", sku: "CAD-101" },
    { title: "Patagonia L Retro Pullover Two", sku: "CAD-102" },
    { title: "Patagonia L Trail Vest Three", sku: "CAD-103" },
  ];
  const ids: string[] = [];
  try {
    for (const draft of drafts) {
      const id = await createListing(request, draft.title);
      ids.push(id);
      await saveValidDraft(request, id, draft.title, draft.sku);
      const readyRes = await request.put(`/api/conversations/${id}/schedule/ready`, { data: { ready_to_list: true } });
      expect(readyRes.ok(), await readyRes.text()).toBe(true);
    }

    await page.goto("/");
    if (phone) {
      await page.getByRole("button", { name: "Open navigation" }).click();
    }
    await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Automations" }).click();

    const section = page.locator("section").filter({
      has: page.getByRole("heading", { name: "Scheduled draft publishing" }),
    });
    await expect(section.getByText("Publishing cadence", { exact: true })).toBeVisible();
    await section.getByRole("button", { name: "Edit cadence" }).click();
    await section.getByLabel("Drafts per day").fill("2");
    await section.getByLabel("Cadence window start").fill("10:00");
    await section.getByLabel("Cadence window end").fill("14:00");
    await section.getByRole("button", { name: "Save cadence" }).click();
    await expect(section.getByText("2/day · 10:00 AM–2:00 PM · Every day · Starts next day")).toBeVisible();

    for (const draft of drafts) {
      const row = section.locator("li").filter({ hasText: draft.title });
      await expect(row).toBeVisible();
      await row.getByRole("checkbox").click();
    }
    await section.getByRole("button", { name: "Add to cadence (3)" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Add to cadence" }).click();
    await expect(page.getByRole("alertdialog")).toBeHidden();
    await expect(section.getByText("Added 3 drafts to cadence.")).toBeVisible();
    await page.screenshot({ path: info.outputPath("cadence-automations.png"), fullPage: true, animations: "disabled" });

    // Inspect all 3 cadence drafts ordered chronologically (earliest slot -> latest slot).
    const schedules = await Promise.all(
      ids.map(async (id, index) => ({
        id,
        title: drafts[index].title,
        ...(await (await request.get(`/api/conversations/${id}/schedule`)).json()),
      })),
    );
    schedules.sort((a, b) => String(a.scheduled_publish_at).localeCompare(String(b.scheduled_publish_at)));
    const [slot1, slot2, slot3] = schedules;
    expect(slot1.scheduled_mode).toBe("cadence");
    expect(slot2.scheduled_mode).toBe("cadence");
    expect(slot3.scheduled_mode).toBe("cadence");
    expect(slot1.scheduled_publish_at < slot2.scheduled_publish_at).toBe(true);
    expect(slot2.scheduled_publish_at < slot3.scheduled_publish_at).toBe(true);

    // Unschedule slot 1 -> slot 3 automatically reflows forward into slot 2's time.
    await section.locator("li").filter({ hasText: slot1.title }).getByRole("button", { name: "Unschedule", exact: true }).click();
    await expect(section.getByText("Draft unscheduled.")).toBeVisible();
    const afterSlot3 = await (await request.get(`/api/conversations/${slot3.id}/schedule`)).json();
    expect(afterSlot3.scheduled_publish_at).toBe(slot2.scheduled_publish_at);

    // Open the unscheduled draft and schedule it from the per-draft Schedule dialog in Cadence mode.
    await section.locator("li").filter({ hasText: slot1.title }).getByRole("button", { name: "Open listing" }).click();
    if (phone) {
      const listingTab = page.getByRole("tab", { name: "Listing", exact: true });
      if (await listingTab.isVisible()) await listingTab.click();
      await page.getByRole("button", { name: "More listing actions" }).click();
      await page.getByRole("menuitem", { name: "Schedule…" }).click();
    } else {
      await page.getByRole("toolbar", { name: "Listing actions" }).getByRole("button", { name: "Schedule…" }).click();
    }
    const dialog = page.getByRole("dialog", { name: "Schedule publishing" });
    await expect(dialog.getByRole("button", { name: "Add to cadence" })).toBeVisible();
    await page.screenshot({ path: info.outputPath("cadence-dialog.png"), animations: "disabled" });
    await dialog.getByRole("button", { name: "Add to cadence" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Add to cadence" }).click();
    await expect(dialog.getByText(/^In cadence ·/)).toBeVisible();
  } finally {
    for (const id of ids) {
      await request.delete(`/api/conversations/${id}`);
    }
  }
});

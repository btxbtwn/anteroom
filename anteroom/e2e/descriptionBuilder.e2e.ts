import type { Locator, Page } from "@playwright/test";
import { expect, test } from "./fixtures";

test.beforeEach(async ({ page }) => {
  await page.route(/\/api\/updates(?:\/progress)?$/, (route) =>
    route.fulfill({ json: { available: false, status: "idle" } }),
  );
});

async function openListingFormulas(page: Page, phone: boolean, { expectBuilder = false } = {}) {
  // Leave the previous document before re-opening the same URL in WebKit.
  if (expectBuilder) await page.goto("about:blank");
  await page.goto("/");
  if (phone) await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const sections = page.getByRole("navigation", { name: "Settings sections" });
  await sections.getByRole("button", { name: "Listings", exact: true }).click();
  const formulas = page.locator("#listing-formulas");
  await formulas.scrollIntoViewIfNeeded();
  await expect(formulas.getByRole("switch", { name: "Use custom description formula" })).toBeVisible({
    timeout: 15_000,
  });
  if (expectBuilder) {
    await expect(formulas.locator('[data-slot="description-active-zone"]')).toBeVisible({
      timeout: 15_000,
    });
  }
  return formulas;
}

async function activeOrder(formulas: Locator): Promise<string[]> {
  return formulas
    .locator('[data-slot="description-active-block"]')
    .evaluateAll((rows) => rows.map((row) => row.getAttribute("data-block-id") || ""));
}

// dnd-kit suppresses clicks for 50 ms after mouseup. Give a new button
// press its own down/up interval so the sensor can't swallow the click.
const afterDrop = { delay: 75 };

async function mouseDrag(page: Page, from: Locator, to: Locator, targetYFraction = 0.25) {
  await from.scrollIntoViewIfNeeded();
  const start = (await from.boundingBox())!;
  const end = (await to.boundingBox())!;
  const x0 = start.x + start.width / 2;
  const y0 = start.y + start.height / 2;
  const x1 = end.x + end.width / 2;
  const y1 = end.y + end.height * targetYFraction;
  await page.mouse.move(x0, y0);
  await page.mouse.down();
  for (let step = 1; step <= 12; step += 1) {
    await page.mouse.move(x0 + ((x1 - x0) * step) / 12, y0 + ((y1 - y0) * step) / 12);
  }
  await page.mouse.up();
}

test("description maker supports dragging, dropping, reordering, and saving attributes", async ({
  page,
  request,
  phone,
}) => {
  test.setTimeout(120_000);
  const original = await (await request.get("/api/settings/formulas")).json();
  try {
    expect(
      (await request.put("/api/settings/formulas", { data: { title: "", description: "" } })).ok(),
    ).toBe(true);

    const formulas = await openListingFormulas(page, phone);
    const titleToggle = formulas.getByRole("switch", { name: "Use custom title formula" });
    const descToggle = formulas.getByRole("switch", { name: "Use custom description formula" });
    await expect(titleToggle).toHaveAttribute("aria-checked", "false");
    await expect(descToggle).toHaveAttribute("aria-checked", "false");
    await expect(formulas.locator('[data-slot="description-active-zone"]')).toHaveCount(0);

    // Opt in to the custom description formula to reveal the drag-and-drop builder.
    await descToggle.click();
    await expect(descToggle).toHaveAttribute("aria-checked", "true");
    await expect(formulas.locator('[data-slot="description-active-zone"]')).toBeVisible({
      timeout: 15_000,
    });
    await expect.poll(() => activeOrder(formulas)).toEqual(["vibe", "flaws", "measurements"]);

    if (phone) {
      // Every available attribute row and its + button must stay inside the phone viewport.
      const addItemButton = formulas.getByRole("button", { name: "Add Brand, item, color, and size" });
      await addItemButton.scrollIntoViewIfNeeded();
      const box = (await addItemButton.boundingBox())!;
      const viewport = page.viewportSize()!;
      expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);

      // Single-pointer accessible controls work cleanly on phones without dragging.
      await formulas.getByRole("button", { name: "Add Material" }).click();
      await expect.poll(() => activeOrder(formulas)).toEqual([
        "vibe",
        "flaws",
        "measurements",
        "material",
      ]);
      await formulas.getByRole("button", { name: "Move Measurements up" }).click();
      await formulas.getByRole("button", { name: "Move Measurements up" }).click();
      await expect.poll(() => activeOrder(formulas)).toEqual([
        "measurements",
        "vibe",
        "flaws",
        "material",
      ]);
      await formulas.getByRole("button", { name: "Remove Flaws" }).click();
      await expect.poll(() => activeOrder(formulas)).toEqual([
        "measurements",
        "vibe",
        "material",
      ]);
    } else {
      // Move across the same row's midpoint without leaving its drop target.
      const material = formulas.getByRole("button", { name: "Drag Material into description" });
      await material.scrollIntoViewIfNeeded();
      const start = (await material.boundingBox())!;
      const flaws = formulas.locator('[data-slot="description-active-block"][data-block-id="flaws"]');
      const row = (await flaws.boundingBox())!;
      const x = row.x + row.width / 2;
      const indicator = formulas.locator('[data-slot="description-drop-indicator"]');
      await page.mouse.move(start.x + start.width / 2, start.y + start.height / 2);
      await page.mouse.down();
      await page.mouse.move(x, row.y + row.height * 0.8, { steps: 12 });
      await expect.poll(async () => (await indicator.boundingBox())?.y ?? 0).toBeGreaterThan(
        row.y + row.height / 2,
      );
      await page.mouse.move(x, row.y + row.height * 0.2, { steps: 4 });
      await expect(flaws.locator("xpath=preceding-sibling::*[1]")).toHaveAttribute(
        "data-slot", "description-drop-indicator",
      );
      await page.mouse.up();
      await expect.poll(() => activeOrder(formulas)).toEqual([
        "vibe",
        "material",
        "flaws",
        "measurements",
      ]);

      // Drag Measurements to the top of the description.
      await mouseDrag(
        page,
        formulas.locator('[data-slot="description-active-block"][data-block-id="measurements"] button[aria-label="Drag to reorder Measurements"]'),
        formulas.locator('[data-slot="description-active-block"][data-block-id="vibe"]'),
        0.2,
      );
      await expect.poll(() => activeOrder(formulas)).toEqual([
        "measurements",
        "vibe",
        "material",
        "flaws",
      ]);

      // Drag Flaws out to Available attributes to remove it.
      await mouseDrag(
        page,
        formulas.locator('[data-slot="description-active-block"][data-block-id="flaws"] button[aria-label="Drag to reorder Flaws"]'),
        formulas.locator('[data-slot="description-available-zone"]'),
        0.5,
      );
      await expect.poll(() => activeOrder(formulas)).toEqual([
        "measurements",
        "vibe",
        "material",
      ]);
    }

    // Live preview reflects the exact new order before saving.
    const previewText = await formulas
      .locator('[data-slot="description-formula-preview"]')
      .innerText();
    expect(previewText.indexOf("Measurements:")).toBeGreaterThanOrEqual(0);
    expect(previewText.indexOf("Measurements:")).toBeLessThan(
      previewText.indexOf("{trendy vibe/style keyword sentence with period}"),
    );
    expect(
      previewText.indexOf("{trendy vibe/style keyword sentence with period}"),
    ).toBeLessThan(previewText.indexOf("Material:"));
    expect(previewText).not.toContain("Flaws:");

    // Persist and verify after full reload.
    await formulas.getByRole("button", { name: "Save description formula" }).click(afterDrop);
    await expect(formulas.getByRole("button", { name: "Save description formula" })).toBeDisabled({
      timeout: 15_000,
    });

    const reloadedFormulas = await openListingFormulas(page, phone, { expectBuilder: true });
    await expect.poll(() => activeOrder(reloadedFormulas)).toEqual([
      "measurements",
      "vibe",
      "material",
    ]);

    if (!phone) {
      // Clearing all sections leaves an empty drop zone that still accepts dragged attributes.
      await reloadedFormulas.getByRole("button", { name: "Clear", exact: true }).click();
      await expect.poll(() => activeOrder(reloadedFormulas)).toEqual([]);
      await mouseDrag(
        page,
        reloadedFormulas.locator('[data-slot="description-available-block"][data-block-id="care"] button[aria-label="Drag Care into description"]'),
        reloadedFormulas.locator('[data-slot="description-active-zone"]'),
        0.5,
      );
      await expect.poll(() => activeOrder(reloadedFormulas)).toEqual(["care"]);
    }

    // Reset restores the built-in default order while staying opted in.
    const reset = reloadedFormulas.getByRole("button", { name: "Reset to default" });
    const [saved] = await Promise.all([
      page.waitForResponse((response) =>
        response.url().endsWith("/api/settings/formulas") && response.request().method() === "PUT",
      ),
      reset.click(afterDrop),
    ]);
    expect(saved.ok()).toBe(true);
    await expect(reset).toBeDisabled();
    const defaults = ["vibe", "flaws", "measurements"];
    await expect.poll(() => activeOrder(reloadedFormulas)).toEqual(defaults);
    const resetFormulas = await openListingFormulas(page, phone, { expectBuilder: true });
    await expect.poll(() => activeOrder(resetFormulas)).toEqual(defaults);

    // Opting back out hides the custom builder and persists across reload.
    const reloadedToggle = resetFormulas.getByRole("switch", { name: "Use custom description formula" });
    await reloadedToggle.click();
    await expect(reloadedToggle).toHaveAttribute("aria-checked", "false");
    await expect(resetFormulas.locator('[data-slot="description-active-zone"]')).toHaveCount(0);
  } finally {
    await request.put("/api/settings/formulas", {
      data: {
        title: original.title || "",
        description: original.description || "",
        title_enabled: Boolean(original.title_enabled),
        description_enabled: Boolean(original.description_enabled),
      },
    });
  }
});

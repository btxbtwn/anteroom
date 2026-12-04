import { createListing, expect, openListing, test, titleBox } from "./fixtures";

const SECTIONS = ["Item", "Condition & details", "Pricing", "Description", "Color & department", "Measurements (in)", "Shipping", "Notes"];
// The order a seller fills the General form in; screen order must match it.
const ROWS = ["category_path", "title", "condition", "size", "brand", "price", "description",
  "primaryColor", "secondaryColor", "department", "weight_lb", "weight_oz", "package_dimensions_in", "zipCode"];

test("inventory fields move out of General and save from a marketplace tab", async ({ page, phone, request }, info) => {
  test.setTimeout(150_000);
  const title = `E2E general order ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  try {
    await openListing(page, phone, title);
    await expect(await titleBox(page, phone)).toBeVisible({ timeout: 30_000 });
    const form = page.getByRole("group", { name: "General listing fields" });

    await expect(form.getByRole("heading", { level: 3 })).toHaveText(SECTIONS);

    // Document order (what Tab follows) is the order on screen: top to bottom, then left to right.
    const rows = form.locator("[data-listing-row]");
    expect(await rows.evaluateAll((els) => els.map((el) => (el as HTMLElement).dataset.listingRow)))
      .toEqual(ROWS);
    const boxes = [];
    for (const key of ROWS) boxes.push((await form.locator(`[data-listing-row="${key}"]`).boundingBox())!);
    for (let index = 1; index < boxes.length; index++) {
      const [before, after] = [boxes[index - 1]!, boxes[index]!];
      const sameRow = Math.abs(before.y - after.y) < 4;
      expect(sameRow ? after.x > before.x : after.y > before.y, `${ROWS[index]} follows ${ROWS[index - 1]}`).toBe(true);
    }
    // Phones get one column.
    if (phone) expect(Math.abs(boxes[2]!.x - boxes[3]!.x)).toBeLessThan(1);

    const inventory = page.getByRole("group", { name: "Inventory details" });
    const sku = inventory.getByLabel("SKU", { exact: true });
    const labels = inventory.getByRole("combobox", { name: "Labels" });
    const cost = inventory.getByLabel("Cost of goods", { exact: true });
    const quantity = inventory.getByRole("spinbutton", { name: "Quantity", exact: true });
    for (const input of [sku, labels, cost, quantity]) await expect(input).toBeVisible();

    const marketplaces = page.getByRole("navigation", { name: "Marketplaces" });
    const general = marketplaces.getByRole("button", { name: phone ? "Form, General" : "General", exact: true });
    await expect(general.locator('svg[viewBox="100 100 824 824"]')).toBeVisible();
    if (phone) {
      await general.click();
      const generalOption = page.getByRole("menuitem", { name: "General", exact: true });
      await expect(generalOption.locator('svg[viewBox="100 100 824 824"]')).toBeVisible();
      await page.getByRole("menuitem", { name: /^Depop\b/ }).click();
    } else {
      await marketplaces.getByText("Depop", { exact: true }).click();
    }
    await expect(page.getByRole("group", { name: "Depop listing fields" })).toBeVisible();
    await expect(page.locator(`[id="${await quantity.getAttribute("id")}"]`)).toHaveCount(1);

    await sku.fill("E2E-SKU-1");
    await labels.fill("E2E test bin");
    await labels.press(",");
    await cost.fill("7.25");
    await quantity.fill("3");
    await quantity.blur();

    await expect.poll(async () => {
      const [document, conversation] = await Promise.all([
        (await request.get(`/api/conversations/${id}/listing`)).json(),
        (await request.get(`/api/conversations/${id}`)).json(),
      ]);
      return {
        sku: document.listing?.sku, cost: document.listing?.cost, quantity: document.listing?.quantity,
        labels: JSON.parse(conversation.notes || "{}").vendooLabels,
      };
    }, { timeout: 30_000 }).toEqual({ sku: "E2E-SKU-1", cost: 7.25, quantity: 3, labels: "E2E test bin" });

    await page.reload();
    if (phone) await page.getByRole("tablist", { name: "Listing views" }).getByRole("tab", { name: "Listing" }).click();
    await expect(sku).toHaveValue("E2E-SKU-1");
    await expect(inventory.getByRole("button", { name: "Remove E2E test bin from this item" })).toBeVisible();
    await expect(cost).toHaveValue("7.25");
    await expect(quantity).toHaveValue("3");
    if (phone) {
      await marketplaces.getByRole("button", { name: /^Form,/ }).click();
      await page.getByRole("menuitem", { name: "General", exact: true }).click();
    } else {
      await general.click();
    }
    await expect(await titleBox(page, phone)).toBeVisible();
    await quantity.scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath("marketplace-inventory-fields.png") });
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

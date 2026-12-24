import { createListing, expect, test, titleBox } from "./fixtures";

test("a duplicate SKU warns without blocking save and can be cleared", async ({ page, phone, request }, info) => {
  test.setTimeout(120_000);
  const title = `Blue denim jacket ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  const other = await createListing(request, "Vintage canvas jacket");
  try {
    const saved = await request.put(`/api/conversations/${other}/listing`, { data: {
      expected_revision_id: "", listing: { title: "Vintage canvas jacket", sku: "BIN-42" },
    } });
    expect(saved.ok()).toBe(true);
    await page.goto(`/?listing=${id}`);
    await expect(await titleBox(page, phone)).toBeVisible({ timeout: 30_000 });
    await expect(page.locator(`[data-loaded-listing="${id}"]`)).toBeAttached({ timeout: 30_000 });
    const inventory = page.getByRole("group", { name: "Inventory details" });
    const sku = inventory.getByLabel("SKU", { exact: true });
    const warning = inventory.getByText("SKU already in use");
    await sku.fill(" bin-42 ");
    await expect(warning).toBeVisible();
    await expect(inventory.getByRole("link", { name: "View listing" })).toHaveAttribute("href", `?listing=${other}`);
    await sku.blur();
    const readSku = async () => (await (await request.get(`/api/conversations/${id}/listing`)).json()).listing?.sku;
    await expect.poll(readSku, { timeout: 15_000 }).toBe(" bin-42 ");
    await warning.scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath("duplicate-sku.png") });
    const opened = page.waitForEvent("popup");
    await inventory.getByRole("link", { name: "View listing" }).click();
    const match = await opened;
    await expect(match.locator(`[data-loaded-listing="${other}"]`)).toBeAttached({ timeout: 30_000 });
    await match.close();
    await page.emulateMedia({ reducedMotion: "reduce" });
    await inventory.getByRole("button", { name: "Clear SKU" }).click();
    await expect(sku).toHaveValue("");
    await expect(warning).toHaveCount(0);
    await expect.poll(readSku, { timeout: 15_000 }).toBe("");
    await sku.fill("BIN-42");
    await expect(warning).toBeVisible();
    await sku.fill("BIN-420");
    await expect(warning).toHaveCount(0);
    await sku.blur();
    await expect.poll(readSku, { timeout: 15_000 }).toBe("BIN-420");
  } finally {
    await request.delete(`/api/conversations/${id}`);
    await request.delete(`/api/conversations/${other}`);
  }
});

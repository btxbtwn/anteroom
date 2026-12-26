import { test } from "./draftWithPhoto";
import { expect } from "./fixtures";

/**
 * Settings → Connections → Import from a marketplace: the full-width screen
 * opens from the marketplace's row or from Settings search, Open item leaves for
 * the item, and Settings comes back to the same Import screen.
 */
test("Open item on an Import screen comes back to that screen", async ({ page, draftWithPhoto, phone }, info) => {
  test.setTimeout(90_000);
  const title = `Imported coat ${crypto.randomUUID().slice(0, 6)}`;
  const id = await draftWithPhoto(title);
  await page.route(/\/api\/updates(?:\/progress)?$/, route => route.fulfill({ json: { available: false, status: "idle" } }));
  await page.route("**/api/marketplace-accounts**", route => route.fulfill({ json: {
    accounts: { ebay: { connected: true, label: "Sample seller", connectedAt: 1, pending: false } },
    relay: { running: false, connected: false },
  } }));
  // eBay is read only: the screen lists the active listing, already linked to the local item.
  const writes: string[] = [];
  await page.route("**/api/ebay/import**", route => {
    if (route.request().method() !== "GET") writes.push(route.request().url());
    return route.fulfill({ json: { page: 1, total: 1, has_more: false, rows: [
      { id: "123456789012", title, price: "45.00", quantity: 1, reason: null, conversation_id: id },
    ] } });
  });

  await page.goto("/");
  if (phone) await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  // Settings search opens the Import screen directly.
  await page.getByRole("combobox", { name: "Search settings" }).fill("import from ebay");
  await page.getByRole("listbox", { name: "Settings search results" }).getByRole("option", { name: /Import from eBay/ }).click();
  const main = page.getByRole("main");
  await expect(main.getByRole("heading", { name: "Import from eBay", exact: true })).toBeVisible({ timeout: 45_000 });
  await expect(main.getByRole("button", { name: "Back to Connections" })).toBeFocused();
  await expect(main.getByText(title, { exact: true })).toBeVisible();
  await page.screenshot({ path: info.outputPath("import-ebay.png") });

  await main.getByRole("button", { name: "Open item" }).first().click();
  await expect(page).toHaveURL(new RegExp(`listing=${id}`));
  if (phone) await page.getByRole("button", { name: "Back to Import from eBay" }).click();
  else await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Settings", exact: true }).click();
  await expect(main.getByRole("heading", { name: "Import from eBay", exact: true })).toBeVisible();
  await expect(main.getByText(title, { exact: true })).toBeVisible();
  expect(writes).toEqual([]);
});

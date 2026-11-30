import { createListing, expect, openListing, test } from "./fixtures";

const SHOTS = process.env.STOCK_LOCATION_SHOTS;

test.beforeEach(async ({ page }) => {
  await page.route(/\/api\/updates(?:\/progress)?$/, (route) =>
    route.fulfill({ json: { available: false, status: "idle" } }),
  );
});

test("a seller adds two stock locations in Settings and places an item in one", async ({ page, request, phone }, testInfo) => {
  const tag = `${testInfo.project.name}-${Date.now() % 100000}`;
  const cityA = `City A ${tag}`;
  const cityB = `City B ${tag}`;
  const title = `Stocked tee ${tag}`;
  const placed = await createListing(request, title);
  const made: string[] = [];
  try {
    await page.goto("/");
    if (phone) await page.getByRole("button", { name: "Open navigation" }).click();
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await page.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: "Listings", exact: true }).click();
    const row = page.locator("#stock-locations");
    await row.scrollIntoViewIfNeeded();
    for (const [name, zip] of [[cityA, "71101"], [cityB, "70112"]]) {
      await row.getByLabel("New location name").fill(name);
      await row.getByLabel("New location ZIP").fill(zip);
      await row.getByRole("button", { name: "Add location" }).click();
      await expect(row.getByLabel(`${name} name`)).toHaveValue(name);
    }
    const saved = (await (await request.get("/api/stock-locations")).json()).locations as { id: string; name: string }[];
    made.push(...saved.filter((location) => [cityA, cityB].includes(location.name)).map((location) => location.id));
    expect(made).toHaveLength(2);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/settings-${testInfo.project.name}.png` });

    // A bad ZIP cannot be added.
    await row.getByLabel("New location name").fill("Nowhere");
    await row.getByLabel("New location ZIP").fill("711");
    await expect(row.getByRole("button", { name: "Add location" })).toBeDisabled();

    await openListing(page, phone, title);
    if (phone) await page.getByRole("tab", { name: "Listing", exact: true }).click();
    const picker = page.getByLabel("Stock location");
    await picker.scrollIntoViewIfNeeded();
    await picker.selectOption({ label: `${cityA} · 71101` });
    await expect.poll(async () => (await (await request.get(`/api/conversations/${placed}`)).json()).stock_location_id)
      .toBe(saved.find((location) => location.name === cityA)!.id);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/item-${testInfo.project.name}.png` });
    await page.reload();
    if (phone) await page.getByRole("tab", { name: "Listing", exact: true }).click();
    await expect(page.getByLabel("Stock location")).toHaveValue(saved.find((location) => location.name === cityA)!.id);

  } finally {
    for (const id of made) await request.delete(`/api/stock-locations/${id}`);
    await request.delete(`/api/conversations/${placed}`);
  }
});

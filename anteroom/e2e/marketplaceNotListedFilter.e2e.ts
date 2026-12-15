import { expect, test } from "./fixtures";

test("filters sidebar and inventory table by multiple Not listed on marketplaces at once", async ({
  page,
  phone,
  request,
  createConversation,
}, info) => {
  const stamp = Date.now();
  const ebayPoshTitle = `E2E crosslist ${stamp} eBay Poshmark`;
  const plusMercariTitle = `E2E crosslist ${stamp} plus Mercari`;
  const plusDepopTitle = `E2E crosslist ${stamp} plus Depop`;

  const created: { title: string; id: string; markets: string[] }[] = [
    { title: ebayPoshTitle, id: "", markets: ["ebay", "poshmark"] },
    { title: plusMercariTitle, id: "", markets: ["ebay", "poshmark", "mercari"] },
    { title: plusDepopTitle, id: "", markets: ["ebay", "poshmark", "depop"] },
  ];
  const markUrl = (market: string, index: number): string => {
    const suffix = String((stamp % 100000) * 10 + index).padStart(6, "0");
    if (market === "ebay") return `https://www.ebay.com/itm/256400${suffix}`;
    if (market === "poshmark") return `https://poshmark.com/listing/6adc371572e62463d9${suffix}`;
    if (market === "mercari") return `https://www.mercari.com/us/item/m10000${suffix}/`;
    return `https://www.depop.com/products/e2e-crosslist-${suffix}/`;
  };
  try {
    for (const [index, item] of created.entries()) {
      const res = await createConversation({ title: item.title, notes: "" });
      expect(res.ok(), await res.text()).toBe(true);
      item.id = (await res.json()).id;
      for (const market of item.markets) {
        const mark = await request.post(`/api/conversations/${item.id}/marketplace-listings/${market}/mark`, {
          data: { state: "listed", url: markUrl(market, index) },
        });
        expect(mark.ok(), await mark.text()).toBe(true);
      }
    }

  await page.goto("/");
  if (phone) {
    await page.getByRole("button", { name: "Open navigation" }).click();
    await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Inventory" }).click();
  }
  await page.getByRole("searchbox", { name: /^Search listings/ }).fill(`E2E crosslist ${stamp}`);
  const listings = page.getByRole("list", { name: "Listings" });
  await expect(listings.getByRole("link", { name: ebayPoshTitle, exact: true })).toBeVisible();
  await expect(listings.getByRole("link", { name: plusMercariTitle, exact: true })).toBeVisible();
  await expect(listings.getByRole("link", { name: plusDepopTitle, exact: true })).toBeVisible();

  // Sidebar: filter for items not listed on Mercari AND Depop at the same time.
  await page.getByRole("button", { name: /^Filters/ }).first().click();
  await expect(page.getByRole("menuitemcheckbox", { name: /^Needs action/ })).toBeVisible();
  await page.getByRole("menuitemcheckbox", { name: /^Not listed on Mercari/ }).click();
  await page.getByRole("menuitemcheckbox", { name: /^Not listed on Depop/ }).click();
  await page.screenshot({ path: info.outputPath("sidebar-not-listed-menu.png") });
  await page.keyboard.press("Escape");

  await expect(listings.getByRole("link", { name: ebayPoshTitle, exact: true })).toBeVisible();
  await expect(listings.getByRole("link", { name: plusMercariTitle, exact: true })).toHaveCount(0);
  await expect(listings.getByRole("link", { name: plusDepopTitle, exact: true })).toHaveCount(0);

  // Inventory table: same multi-choice Not listed on filter.
  await page.getByRole("button", { name: "Inventory table" }).click();
  const tableRegion = phone
    ? page.getByRole("list", { name: "Inventory" })
    : page.getByRole("table", { name: "Inventory" });
  await expect(tableRegion.getByText(ebayPoshTitle)).toBeVisible();
  await expect(tableRegion.getByText(plusMercariTitle)).toBeVisible();
  await expect(tableRegion.getByText(plusDepopTitle)).toBeVisible();

  const tableFiltersButton = page.locator("main").getByRole("button", { name: /^Filters/ });
  await tableFiltersButton.click();
  await expect(page.getByRole("menuitemcheckbox", { name: /^Needs action/ })).toBeVisible();
  await page.getByRole("menuitemcheckbox", { name: /^Not listed on Mercari/ }).click();
  await page.getByRole("menuitemcheckbox", { name: /^Not listed on Depop/ }).click();
  await page.screenshot({ path: info.outputPath("table-not-listed-menu.png") });
  await page.keyboard.press("Escape");

    await expect(tableRegion.getByText(ebayPoshTitle)).toBeVisible();
    await expect(tableRegion.getByText(plusMercariTitle)).toHaveCount(0);
    await expect(tableRegion.getByText(plusDepopTitle)).toHaveCount(0);
  } finally {
    for (const item of created) {
      if (!item.id) continue;
      for (const market of item.markets) {
        await request.post(`/api/conversations/${item.id}/marketplace-listings/${market}/mark`, {
          data: { state: "not_listed" },
        });
      }
    }
  }
});

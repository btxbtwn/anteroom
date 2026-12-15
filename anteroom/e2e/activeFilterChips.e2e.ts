import { expect, test } from "./fixtures";

test("shows removable active filter chips and Clear filters in empty sidebar and inventory table", async ({
  page,
  phone,
  request,
  createConversation,
}, info) => {
  const stamp = Date.now();
  const title = `E2E filter chips ${stamp}`;
  const res = await createConversation({ title, notes: "" });
  expect(res.ok(), await res.text()).toBe(true);
  const { id } = await res.json();
  try {
    const mark = await request.post(`/api/conversations/${id}/marketplace-listings/ebay/mark`, {
      data: { state: "listed", url: `https://www.ebay.com/itm/256499${String(stamp).slice(-6)}` },
    });
    expect(mark.ok(), await mark.text()).toBe(true);

  await page.goto("/");
  if (phone) {
    await page.getByRole("button", { name: "Open navigation" }).click();
    await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Inventory" }).click();
  }

  const sidebar = page.locator("#listings-sidebar");
  const listings = page.getByRole("list", { name: "Listings" });
  const searchBox = page.getByRole("searchbox", { name: /^Search listings/ });
  await searchBox.fill(title);
  await expect(listings.getByRole("link", { name: title, exact: true })).toBeVisible();

  // Sidebar: apply Favorites + Not listed on Mercari -> chips appear and empty state names filters + search.
  await sidebar.getByRole("button", { name: /^Filters/ }).click();
  await page.getByRole("menuitemcheckbox", { name: /^Favorites/ }).click();
  await page.getByRole("menuitemcheckbox", { name: /^Not listed on Mercari/ }).click();
  await page.keyboard.press("Escape");

  const sidebarChips = sidebar.getByRole("group", { name: "Active filters" });
  await expect(sidebarChips).toBeVisible();
  await expect(sidebarChips.getByRole("button", { name: "Remove Favorites filter" })).toBeVisible();
  await expect(sidebarChips.getByRole("button", { name: "Remove Not listed on Mercari filter" })).toBeVisible();
  await expect(sidebarChips.getByRole("button", { name: "Clear all", exact: true })).toBeVisible();

  await expect(
    sidebar.getByText(`No matching listings for "${title}" with Favorites and Not listed on Mercari.`),
  ).toBeVisible();
  const sidebarClear = sidebar.getByRole("button", { name: "Clear filters", exact: true });
  await expect(sidebarClear).toBeVisible();

  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await page.screenshot({ path: info.outputPath("sidebar-chips-empty-dark.png") });
  await page.evaluate(() => document.documentElement.classList.remove("dark"));
  await page.screenshot({ path: info.outputPath("sidebar-chips-empty-light.png") });

  // Remove only the Favorites chip: Not listed on Mercari remains and the listing returns.
  await sidebarChips.getByRole("button", { name: "Remove Favorites filter" }).click();
  await expect(sidebarChips.getByRole("button", { name: "Remove Favorites filter" })).toHaveCount(0);
  await expect(sidebarChips.getByRole("button", { name: "Remove Not listed on Mercari filter" })).toBeVisible();
  await expect(listings.getByRole("link", { name: title, exact: true })).toBeVisible();

  // Trigger an empty state again with a non-matching search + filter, then clear from the empty list.
  await searchBox.fill(`${title} missing`);
  await expect(
    sidebar.getByText(`No matching listings for "${title} missing" with Not listed on Mercari.`),
  ).toBeVisible();
  await sidebarClear.click();
  await expect(sidebarChips).toHaveCount(0);
  await expect(searchBox).toHaveValue("");

  // Inventory table: apply Favorites + Not listed on Mercari, inspect chips & empty state, then clear.
  await page.getByRole("button", { name: "Inventory table" }).click();
  const main = page.locator("main");
  const tableRegion = phone
    ? main.getByRole("list", { name: "Inventory" })
    : main.getByRole("table", { name: "Inventory" });
  const tableSearch = phone
    ? main.getByRole("searchbox", { name: /^Search listings/ })
    : searchBox;
  await tableSearch.fill(title);
  await expect(tableRegion.getByText(title)).toBeVisible();

  await main.getByRole("button", { name: /^Filters/ }).click();
  await page.getByRole("menuitemcheckbox", { name: /^Favorites/ }).click();
  await page.getByRole("menuitemcheckbox", { name: /^Not listed on Mercari/ }).click();
  await page.keyboard.press("Escape");

  const tableChips = main.getByRole("group", { name: "Active filters" });
  await expect(tableChips).toBeVisible();
  await expect(tableChips.getByRole("button", { name: "Remove Favorites filter" })).toBeVisible();
  await expect(tableChips.getByRole("button", { name: "Remove Not listed on Mercari filter" })).toBeVisible();
  await expect(tableChips.getByRole("button", { name: "Clear all", exact: true })).toBeVisible();
  await expect(
    main.getByText(`No matching listings for "${title}" with Favorites and Not listed on Mercari.`),
  ).toBeVisible();

  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await page.screenshot({ path: info.outputPath("table-chips-empty-dark.png") });
  await page.evaluate(() => document.documentElement.classList.remove("dark"));
  await page.screenshot({ path: info.outputPath("table-chips-empty-light.png") });

  await main.getByRole("button", { name: "Clear filters", exact: true }).click();
  await expect(tableChips).toHaveCount(0);
    await expect(tableSearch).toHaveValue("");
    await expect(tableRegion.getByText(title)).toBeVisible();
  } finally {
    await request.post(`/api/conversations/${id}/marketplace-listings/ebay/mark`, {
      data: { state: "not_listed" },
    });
  }
});

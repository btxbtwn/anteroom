import type { APIRequestContext, APIResponse, Page } from "@playwright/test";
import { expect, showStatusTab, test } from "./fixtures";

const ROW_COUNT = 20;

async function openInventory(page: Page, phone: boolean) {
  if (!phone) return;
  await page.getByRole("button", { name: "Open navigation" }).first().click();
  await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Inventory", exact: true }).click();
}

async function createFavoriteListings(
  request: APIRequestContext,
  createConversation: (data: { title: string; notes: string }) => Promise<APIResponse>,
  prefix: string,
): Promise<{ id: string; title: string }[]> {
  const created: { id: string; title: string }[] = [];
  for (let index = 0; index < ROW_COUNT; index++) {
    const title = `${prefix} ${String(index).padStart(2, "0")}`;
    const response = await createConversation({ title, notes: "" });
    expect(response.ok(), await response.text()).toBe(true);
    const { id } = await response.json() as { id: string };
    const favorite = await request.put(`/api/conversations/${id}/favorite`, { data: { favorite: true } });
    expect(favorite.ok(), await favorite.text()).toBe(true);
    created.push({ id, title });
  }
  return created;
}

async function patchListedStatus(page: Page, ids: string[], status: "active" | "sold") {
  const wanted = new Set(ids);
  await page.route("**/api/conversations", async (route) => {
    if (route.request().method() !== "GET") {
      await route.continue();
      return;
    }
    const response = await route.fetch();
    if (!response.ok()) {
      await route.fulfill({ response });
      return;
    }
    const rows = await response.json() as Array<Record<string, unknown>>;
    const patched = rows.map((row) => wanted.has(String(row.id))
      ? { ...row, status, ...(status === "sold" ? { sold_at: "2026-03-01T12:00:00Z" } : {}) }
      : row);
    const headers = { ...response.headers() };
    delete headers["content-length"];
    delete headers["content-encoding"];
    await route.fulfill({ response, headers, json: patched });
  });
}

async function tableScrollTop(page: Page, phone: boolean): Promise<number> {
  const table = phone
    ? page.locator("main").getByRole("list", { name: "Inventory" })
    : page.locator("main").getByRole("table", { name: "Inventory" });
  return table.evaluate((element) => element.scrollTop);
}

test("inventory table remembers status, filters, sort, search and scroll after opening an item and reloading", async ({
  page,
  phone,
  request,
  createConversation,
}, info) => {
  test.setTimeout(120_000);
  const prefix = `E2E memory table ${info.project.name} ${Date.now()}`;
  const created = await createFavoriteListings(request, createConversation, prefix);
  const ids = created.map((item) => item.id);
  try {
    await patchListedStatus(page, ids, "sold");
    await page.goto("/");
    await openInventory(page, phone);

    const sidebar = page.locator("#listings-sidebar");
    await page.getByRole("searchbox", { name: /^Search listings/ }).fill(prefix);
    await page.getByRole("button", { name: "Inventory table" }).click();

    const main = page.locator("main");
    const soldStatus = main.getByRole("group", { name: "Listing status" }).getByRole("button", { name: /^Sold\b/ });
    await soldStatus.click();
    await expect(soldStatus).toHaveAttribute("aria-pressed", "true");

    await main.getByRole("button", { name: /^Filters/ }).click();
    await page.getByRole("menuitemcheckbox", { name: /^Favorites/ }).click();
    await page.getByRole("menuitemcheckbox", { name: /^Not listed anywhere/ }).click();
    await page.keyboard.press("Escape");
    await expect(main.getByRole("button", { name: "Filters, 2 on" })).toBeVisible();

    await main.getByRole("combobox", { name: "Sort listings" }).click();
    await page.getByRole("option", { name: "Alphabetical (A-Z)" }).click();
    await expect(main.getByRole("combobox", { name: "Sort listings" })).toContainText("Alphabetical (A-Z)");

    const search = phone
      ? main.getByRole("searchbox", { name: /^Search listings/ })
      : sidebar.getByRole("searchbox", { name: /^Search listings/ });
    await expect(search).toHaveValue(prefix);

    const table = phone ? main.getByRole("list", { name: "Inventory" }) : main.getByRole("table", { name: "Inventory" });
    await expect(table.getByText(created[0].title, { exact: true })).toBeVisible({ timeout: 20_000 });

    await table.evaluate((element) => { element.scrollTop = 300; });
    await expect.poll(() => tableScrollTop(page, phone)).toBeGreaterThan(200);
    await expect.poll(() => page.evaluate(() => Number(sessionStorage.getItem("anteroom.inventoryTableScroll.v1:local") || 0))).toBeGreaterThan(200);
    const rememberedScroll = await tableScrollTop(page, phone);

    // Click a row already in view, so opening it does not move the table first.
    const clicked = await table.evaluate((root, { prefix: titlePrefix, topInset }) => {
      const bounds = root.getBoundingClientRect();
      const button = [...root.querySelectorAll("button")].find((candidate) => {
        const rect = candidate.getBoundingClientRect();
        return (candidate.textContent || "").includes(titlePrefix)
          && rect.top >= bounds.top + topInset
          && rect.bottom <= bounds.bottom - 4;
      });
      (button as HTMLElement | undefined)?.click();
      return button?.textContent ?? null;
    }, { prefix, topInset: phone ? 4 : 50 });
    expect(clicked).toContain(prefix);
    await expect(page.locator("[data-loaded-listing]").first()).toBeAttached({ timeout: 20_000 });
    await expect(page).toHaveURL(/[?&]listing=/);

    if (phone) {
      await page.locator(".mobile-workspace-bar").getByRole("button", { name: "Inventory", exact: true }).click();
      await expect(sidebar).toBeVisible();
      await page.getByRole("button", { name: "Inventory table" }).click();
    } else {
      await page.getByRole("button", { name: "Inventory table" }).click();
    }

    const mainAgain = page.locator("main");
    const restoredStatus = mainAgain.getByRole("group", { name: "Listing status" }).getByRole("button", { name: /^Sold\b/ });
    await expect(restoredStatus).toHaveAttribute("aria-pressed", "true");
    await expect(mainAgain.getByRole("button", { name: "Filters, 2 on" })).toBeVisible();
    await expect(mainAgain.getByRole("combobox", { name: "Sort listings" })).toContainText("Alphabetical (A-Z)");
    const restoredSearch = phone
      ? mainAgain.getByRole("searchbox", { name: /^Search listings/ })
      : sidebar.getByRole("searchbox", { name: /^Search listings/ });
    await expect(restoredSearch).toHaveValue(prefix);
    await expect.poll(() => tableScrollTop(page, phone)).toBe(rememberedScroll);

    await page.reload();
    await openInventory(page, phone);
    await page.getByRole("button", { name: "Inventory table" }).click();
    const mainReloaded = page.locator("main");
    await expect(mainReloaded.getByRole("group", { name: "Listing status" }).getByRole("button", { name: /^Sold\b/ }))
      .toHaveAttribute("aria-pressed", "true");
    await expect(mainReloaded.getByRole("button", { name: "Filters, 2 on" })).toBeVisible();
    await expect(mainReloaded.getByRole("combobox", { name: "Sort listings" })).toContainText("Alphabetical (A-Z)");
    const reloadedSearch = phone
      ? mainReloaded.getByRole("searchbox", { name: /^Search listings/ })
      : sidebar.getByRole("searchbox", { name: /^Search listings/ });
    await expect(reloadedSearch).toHaveValue(prefix);
    await expect.poll(() => tableScrollTop(page, phone)).toBe(rememberedScroll);
  } finally {
    // createConversation removes this test's listings even when the flow fails.
  }
});

test("listings sidebar remembers its tab, filters, sort, search and scroll when hidden, shown and reloaded", async ({
  page,
  phone,
  request,
  createConversation,
}, info) => {
  test.setTimeout(120_000);
  const prefix = `E2E memory sidebar ${info.project.name} ${Date.now()}`;
  const created = await createFavoriteListings(request, createConversation, prefix);
  try {
    await page.goto("/");
    await openInventory(page, phone);

    const sidebar = page.locator("#listings-sidebar");
    await showStatusTab(page, "Draft");
    await sidebar.getByRole("button", { name: /^Filters/ }).click();
    await page.getByRole("menuitemcheckbox", { name: /^Favorites/ }).click();
    await page.getByRole("menuitemcheckbox", { name: /^Not listed anywhere/ }).click();
    await page.keyboard.press("Escape");
    await expect(sidebar.getByRole("button", { name: /^Filters/ })).toContainText("2");

    await sidebar.getByRole("button", { name: /^Sort listings:/ }).click();
    await page.getByRole("menuitemradio", { name: "Alphabetical (A-Z)" }).click();
    await expect(sidebar.getByRole("button", { name: /^Sort listings:/ })).toHaveAttribute("aria-label", /Alphabetical \(A-Z\)/);

    await page.getByRole("searchbox", { name: /^Search listings/ }).fill(prefix);
    const listings = page.getByRole("list", { name: "Listings" });
    await expect(listings.getByRole("link", { name: created[0].title, exact: true })).toBeVisible({ timeout: 20_000 });

    if (phone) {
      await page.evaluate(() => window.scrollTo(0, 300));
      await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(200);
      await expect.poll(() => page.evaluate(() =>
        Number((JSON.parse(sessionStorage.getItem("anteroom.listingScroll.v1:local") || "{}") as { mobile?: number }).mobile || 0))).toBeGreaterThan(200);
    } else {
      const scroll = listings.locator("xpath=..");
      await scroll.evaluate((element) => { element.scrollTop = 300; });
      await expect.poll(() => scroll.evaluate((element) => element.scrollTop)).toBeGreaterThan(200);
      await expect.poll(() => page.evaluate(() =>
        Number((JSON.parse(sessionStorage.getItem("anteroom.listingScroll.v1:local") || "{}") as { desktop?: number }).desktop || 0))).toBeGreaterThan(200);
    }
    const rememberedScroll = phone
      ? await page.evaluate(() => window.scrollY)
      : await listings.locator("xpath=..").evaluate((element) => element.scrollTop);

    const assertSidebarState = async () => {
      const current = page.locator("#listings-sidebar");
      await expect(current.getByRole("tablist", { name: "Listing status" }).getByRole("tab", { name: /^Draft\b/ }))
        .toHaveAttribute("aria-selected", "true");
      await expect(current.getByRole("button", { name: /^Filters/ })).toContainText("2");
      await expect(current.getByRole("button", { name: /^Sort listings:/ })).toHaveAttribute("aria-label", /Alphabetical \(A-Z\)/);
      await expect(page.getByRole("searchbox", { name: /^Search listings/ })).toHaveValue(prefix);
    };
    const assertSidebarScroll = async () => {
      if (phone) await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(rememberedScroll);
      else await expect.poll(() => page.getByRole("list", { name: "Listings" }).locator("xpath=..").evaluate((element) => element.scrollTop)).toBe(rememberedScroll);
    };

    if (phone) {
      await page.getByRole("button", { name: "Open navigation" }).first().click();
      await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Today", exact: true }).click();
      await openInventory(page, phone);
    } else {
      await page.getByRole("button", { name: "Hide listings" }).click();
      await expect(sidebar).toBeHidden();
      await page.getByRole("button", { name: "Show listings" }).click();
      await expect(sidebar).toBeVisible();
    }
    await assertSidebarState();
    await assertSidebarScroll();

    await page.reload();
    await openInventory(page, phone);
    await assertSidebarState();
    await assertSidebarScroll();
  } finally {
    // createConversation removes this test's listings even when the flow fails.
  }
});

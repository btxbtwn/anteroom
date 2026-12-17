import { expect, test as base, type APIRequestContext, type APIResponse, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";

// A 1x1 white PNG, enough for an upload; the sandbox provider never reads photos.
const PIXEL = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC",
  "base64",
);

export const test = base.extend<{ phone: boolean; createConversation: (data: { title: string; notes: string }) => Promise<APIResponse> }>({
  // Device projects share a sandbox; remove only the inventory items this test creates.
  createConversation: async ({ request }, use) => {
    const status = await (await request.get("/api/status")).json();
    expect(status.sandbox, "browser tests only run against the sandbox").toBe(true);
    const ids: string[] = [];
    await use(async data => {
      const response = await request.post("/api/conversations", { data });
      if (response.ok()) ids.push((await response.json()).id);
      return response;
    });
    for (const id of ids.reverse()) {
      const response = await request.delete(`/api/conversations/${id}`);
      expect(response.ok(), "Remove this test's inventory item").toBe(true);
    }
  },
  phone: async ({ isMobile }, use) => {
    await use(isMobile);
  },
  // Any uncaught error in the page fails the test, so a broken screen cannot pass quietly.
  page: async ({ page, baseURL }, use) => {
    const errors: string[] = [];
    // WebKit logs a same-origin API read cut off by a reload or navigation (polls,
    // page prefetches) as an access-control failure, even when the app handles it,
    // and Playwright reports that log as a page error. A same-origin request cannot
    // fail a real access-control check, so only that message is ignored.
    const cancelledRead = new RegExp(`/${new URL(baseURL!).host.replace(/\./g, "\\.")}/api/\\S* due to access control checks\\.?$`, "i");
    page.on("pageerror", (error) => {
      if (cancelledRead.test(error.message)) return;
      errors.push(error.message);
    });
    await use(page);
    expect(errors, "uncaught errors in the page").toEqual([]);
  },
});

export { expect };

/** Record fixture sales through the same ledger API sellers use, after the one-time import. */
export async function recordSale(request: APIRequestContext, conversationId: string, amounts: {
  marketplace: string; item_revenue: string; item_cost: string; fees: string | null; shipping_cost: string;
  sold_on?: string | null;
}) {
  const response = await request.post(`/api/conversations/${conversationId}/marketplace-listings/sold`, { data: {
    currency: "USD", shipping_credit: "0", refunds: "0", ...amounts,
    sold_on: amounts.sold_on ?? new Date().toISOString().slice(0, 10), request_id: randomUUID().replaceAll("-", ""),
  } });
  expect(response.ok(), await response.text()).toBe(true);
  const { sale } = await response.json();
  if (amounts.sold_on === null) {
    const undated = await request.put(`/api/sales-ledger/${sale.id}/financials`, { data: {
      ...sale.financials, sold_on: null, expected_revision: sale.financial_revision, expected_order_basis: sale.order_basis,
    } });
    expect(undated.ok(), await undated.text()).toBe(true);
    return undated.json();
  }
  return sale;
}

/** Create a listing with one photo through the API and return its id. */
export async function createListing(request: APIRequestContext, title: string): Promise<string> {
  const status = await (await request.get("/api/status")).json();
  expect(status.sandbox, "browser tests only run against the sandbox").toBe(true);
  const conversation = await (await request.post("/api/conversations", { data: { title } })).json();
  const upload = await request.post(`/api/conversations/${conversation.id}/photos`, {
    multipart: { files: { name: "photo.png", mimeType: "image/png", buffer: PIXEL } },
  });
  expect(upload.ok()).toBe(true);
  return conversation.id;
}

/** Pick an inventory status tab in the sidebar. The inventory opens on Active. */
export async function showStatusTab(page: Page, name: "Draft" | "Active" | "Sold"): Promise<void> {
  const tab = page.getByRole("tablist", { name: "Listing status" }).getByRole("tab", { name: new RegExp(`^${name}\\b`) });
  await tab.click();
  await expect(tab).toHaveAttribute("aria-selected", "true");
}

/**
 * Open a listing from the inventory; on a phone the inventory sits behind the
 * navigation menu. The list only draws the rows near the screen, and earlier
 * tests add listings above the samples, so search for it as a seller would.
 * Search runs within a status tab, so look under each, drafts first.
 */
export async function openListing(page: Page, phone: boolean, title: string, expectedActiveCount?: number): Promise<void> {
  await page.goto("/");
  if (phone) {
    await page.getByRole("button", { name: "Open navigation" }).click();
    await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Inventory" }).click();
  }
  // Counts appear only after the inventory arrives; do not spend the Draft
  // search window waiting for the initial request.
  const activeTab = page.getByRole("tablist", { name: "Listing status" })
    .getByRole("tab", { name: /^Active\b/ });
  await expect(activeTab).toHaveAttribute("title", expectedActiveCount === undefined ? /^Active · \d+$/ : `Active · ${expectedActiveCount}`, { timeout: 30_000 });
  await page.getByRole("searchbox", { name: /^Search listings/ }).fill(title);
  const link = page.getByRole("list", { name: "Listings" }).getByRole("link", { name: title, exact: true });
  const defaultTabs = ["Draft", "Active", "Sold"] as const;
  let tabs: Array<"Draft" | "Active" | "Sold"> = [...defaultTabs];
  const listResponse = await page.request.get("/api/conversations").catch(() => null);
  if (listResponse?.ok()) {
    const items = await listResponse.json().catch(() => []);
    const match = Array.isArray(items)
      ? items.find((item: { title?: string }) => item?.title === title)
      : null;
    const preferred: "Draft" | "Active" | "Sold" | null = match
      ? match.status === "sold"
        ? "Sold"
        : match.status === "active" || match.status === "listed"
            || (Array.isArray(match.direct_marketplaces) && match.direct_marketplaces.length > 0)
            || (Array.isArray(match.vendoo_marketplaces) && match.vendoo_marketplaces.length > 0)
          ? "Active"
          : "Draft"
      : null;
    if (preferred) {
      tabs = [preferred, ...defaultTabs.filter((tab) => tab !== preferred)];
    }
  }
  for (let index = 0; index < tabs.length; index++) {
    const tab = tabs[index];
    await showStatusTab(page, tab);
    if (await link.waitFor({ timeout: index === tabs.length - 1 ? 15_000 : 3_000 }).then(() => true, () => false)) break;
  }
  const id = new URL(await link.getAttribute("href") ?? "", page.url()).searchParams.get("listing");
  if (!id) throw new Error(`Inventory link has no listing ID: ${title}`);
  await link.click();
  // General can mount before the saved values and dropdown choices arrive.
  await expect(page.locator(`[data-loaded-listing="${id}"]`)).toBeAttached();
}

/**
 * Ant's column on a desktop. It starts as the "Ask Ant" launcher on a listing
 * with no chat; open it from there when it is not already open.
 */
export async function openAnt(page: Page) {
  const chat = page.getByRole("region", { name: "Listing chat" });
  const launcher = page.locator("main").getByRole("button", { name: /^Ask Ant/ });
  await expect(chat.or(launcher)).toBeVisible({ timeout: 30_000 });
  if (await launcher.isVisible()) await launcher.click();
  await expect(chat).toBeVisible();
  return chat;
}

/** The editor's Title box; on a phone it is on the Listing tab. */
export async function titleBox(page: Page, phone: boolean) {
  if (phone) await page.getByRole("tab", { name: "Listing" }).click();
  return page.getByRole("group", { name: "General listing fields" }).getByRole("textbox", { name: "Title", exact: true });
}

/**
 * Open a listing's form. A desktop picks it from the rail beside the form; a phone,
 * like the iPhone app, from the form picker above it.
 */
export async function openForm(page: Page, phone: boolean, name: string): Promise<void> {
  const nav = page.getByRole("navigation", { name: "Marketplaces" });
  if (phone) {
    await nav.getByRole("button", { name: /^Form, / }).click();
    await page.getByRole("menuitem", { name: new RegExp(`^${name}`) }).click();
  } else {
    await nav.getByRole("listitem", { name, exact: true }).getByRole("button").first().click();
  }
}

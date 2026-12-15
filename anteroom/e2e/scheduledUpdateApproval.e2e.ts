import { expect, test } from "./fixtures";

const approval = {
  id: "approval-update-sample",
  automation_id: "sample-automation",
  run_id: "sample-run",
  conversation_id: "sample-listing",
  title: "Wool blend overshirt",
  revision_id: "sample-revision",
  action: "update",
  marketplaces: ["ebay", "poshmark"],
  targets: {
    ebay: { listing_id: "123456789012", url: "https://www.ebay.com/itm/123456789012", state: "live", sold_here: false },
    poshmark: { listing_id: "5f0000000000000000000001", url: "https://poshmark.com/listing/5f0000000000000000000001", state: "live", sold_here: false },
  },
  review_token: "0".repeat(64),
  status: "pending",
  state: "waiting for approval",
  changes: {
    price: { before: 45, after: 36 },
    fields: [{ field: "title", before: "Wool overshirt", after: "Wool blend overshirt" }],
    marketplaces: [
      { marketplace: "ebay", before: 45, after: 36 },
      { marketplace: "poshmark", before: 45, after: 36 },
    ],
  },
};

test("an Update approval shows what will change before the seller confirms it", async ({ page, request, phone }, info) => {
  expect((await (await request.get("/api/status")).json()).sandbox, "Use only the offline sandbox").toBe(true);
  await page.route("**/api/automations/approvals", (route) =>
    route.request().method() === "GET" ? route.fulfill({ json: [approval] }) : route.fallback());
  await page.goto("/");
  if (phone) {
    await page.getByRole("button", { name: "Open navigation" }).first().click();
    await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Automations", exact: true }).click();
  } else {
    await page.getByRole("button", { name: "Automations", exact: true }).click();
  }

  await expect(page.getByText("Waiting for approval")).toBeVisible();
  await expect(page.getByText("Update · eBay, Poshmark · Awaiting approval")).toBeVisible();
  await expect(page.getByText("Wool blend overshirt", { exact: true })).toBeVisible();
  await expect(page.getByText("Price $45 → $36")).toBeVisible();
  await expect(page.getByText("Title: Wool overshirt → Wool blend overshirt")).toBeVisible();
  await expect(page.getByText("Marketplace prices: eBay $45 → $36 · Poshmark $45 → $36")).toBeVisible();
  await expect(page.getByRole("button", { name: "Review and approve" })).toBeVisible();

  const name = `scheduled-update-approval-${info.project.name}`;
  const path = info.outputPath(`${name}.png`);
  await page.screenshot({ path, animations: "disabled" });
  await info.attach(name, { path, contentType: "image/png" });
});

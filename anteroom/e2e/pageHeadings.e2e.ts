import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { createListing, expect, openListing, test } from "./fixtures";

async function openPage(page: Page, name: string, phone: boolean) {
  if (phone) await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name, exact: true }).click();
}

async function expectHeadingOne(page: Page) {
  const results = await new AxeBuilder({ page }).withRules(["page-has-heading-one"]).analyze();
  expect(results.violations).toEqual([]);
}

test("Today and Automations keep one sr-only page heading, and Today uses the readable width", async ({ page, phone }, info) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /Needs attention/ })).toBeVisible({ timeout: 5000 });
  for (const name of ["Today", "Automations"]) {
    await openPage(page, name, phone);
    if (name === "Automations") await expect(page.getByRole("button", { name: "New automation" })).toBeVisible();
    const heading = page.locator("h1");
    await expect(heading).toHaveCount(1);
    await expect(heading).toHaveText(name);
    await expect(heading).toHaveClass(/sr-only/);
    await expect(page.locator("main .max-w-7xl")).toHaveCount(0);
    const width = await page.locator("main .max-w-4xl").first().evaluate((el) => el.getBoundingClientRect().width);
    expect(width).toBeLessThanOrEqual(896);
    await expectHeadingOne(page);
  }
  if (phone) await page.goto("/");
  else await openPage(page, "Today", false);
  await page.screenshot({ path: info.outputPath("today.png") });
});

test("phone Today metric cards sit two per row", async ({ page, phone }) => {
  test.skip(!phone, "Phone layout");
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /Needs attention/ })).toBeVisible({ timeout: 5000 });
  const summary = await page.evaluate(() => {
    const heading = [...document.querySelectorAll("h2")].find((node) => node.textContent === "Today's summary")!;
    const grid = heading.closest("section")!.querySelector(":scope > div.grid")!;
    const cards = [...grid.children];
    const top = cards[0]!.getBoundingClientRect().top;
    return {
      columns: getComputedStyle(grid).gridTemplateColumns.split(" ").length,
      firstRow: cards.filter((card) => Math.abs(card.getBoundingClientRect().top - top) < 2).length,
    };
  });
  expect(summary.columns).toBe(2);
  expect(summary.firstRow).toBe(2);
});

test("the listing editor has one sr-only h1 and does not repeat the title on the phone listing tab", async ({ page, phone, request }, info) => {
  test.setTimeout(90_000);
  const title = `Page heading ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  try {
    await openListing(page, phone, title);
    if (phone) {
      // Ant's tab and the Listing tab both name the open listing once, in the top bar.
      await page.getByRole("tab", { name: "Ant", exact: true }).click();
      await expect(page.locator("h1")).toHaveCount(1);
      await expect(page.locator("h1")).toHaveText(title);
      await expectHeadingOne(page);
      await page.getByRole("tab", { name: "Listing", exact: true }).click();
    }
    const heading = page.locator("h1");
    await expect(heading).toHaveCount(1);
    await expect(heading).toHaveText(title);
    await expect(heading).toHaveClass(/sr-only/);
    await expect(page.getByRole("heading", { level: 2, name: title, exact: true })).toHaveCount(0);
    await expectHeadingOne(page);
    await page.screenshot({ path: info.outputPath("listing.png") });
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

test("Settings and Inventory expose one page heading", async ({ page, phone }) => {
  await page.goto("/");
  for (const name of ["Settings", "Inventory"]) {
    await openPage(page, name, phone);
    if (name === "Settings") {
      await expect(page.getByRole("heading", { level: 1, name: "Settings", exact: true })).toHaveCount(1);
    } else {
      await expect(page.getByRole("heading", { level: 1, name: "Inventory", exact: true })).toHaveCount(1);
    }
    await expectHeadingOne(page);
  }
});

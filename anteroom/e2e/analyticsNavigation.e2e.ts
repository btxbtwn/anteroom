import type { Page } from "@playwright/test";
import { expect, test } from "./fixtures";

async function openPage(page: Page, phone: boolean, name: "Today" | "Analytics") {
  if (phone) await page.getByRole("button", { name: "Open navigation" }).first().click();
  await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name, exact: true }).click();
}

test("Analytics keeps its chart, views and state mounted across page switches", async ({ page, phone }) => {
  await page.goto("/");
  await openPage(page, phone, "Analytics");
  const salesTab = page.getByRole("tab", { name: "Sales records", exact: true });
  await expect(salesTab).toBeVisible();
  const salesChart = page.locator('main section[aria-label="Sales overview"] [role="list"]').first();
  await expect(salesChart).toBeVisible();
  await page.evaluate(() => {
    const kept = window as unknown as { analyticsSales?: { tabs?: Element; chart?: Element } };
    kept.analyticsSales = {
      tabs: document.querySelector('main [role="tablist"][aria-label="Analytics views"]') ?? undefined,
      chart: document.querySelector('main section[aria-label="Sales overview"] [role="list"]') ?? undefined,
    };
  });

  await openPage(page, phone, "Today");
  await expect(page.getByRole("heading", { level: 1, name: "Today", exact: true })).toBeVisible();
  // The kept page is hidden from the seller and the accessibility tree.
  await expect(page.getByRole("tab", { name: "Sales records", exact: true })).toHaveCount(0);

  await openPage(page, phone, "Analytics");
  await expect(salesTab).toHaveAttribute("aria-selected", "true");
  await expect(salesChart).toBeVisible();
  const salesKept = await page.evaluate(() => {
    const kept = window as unknown as { analyticsSales?: { tabs?: Element; chart?: Element } };
    const tabs = document.querySelector('main [role="tablist"][aria-label="Analytics views"]');
    const chart = document.querySelector('main section[aria-label="Sales overview"] [role="list"]');
    return Boolean(
      kept.analyticsSales?.tabs && kept.analyticsSales.tabs === tabs && kept.analyticsSales.tabs.isConnected
      && kept.analyticsSales.chart && kept.analyticsSales.chart === chart && kept.analyticsSales.chart.isConnected,
    );
  });
  expect(salesKept).toBe(true);

  // A selected tab, period and chart stay as the seller left them.
  await page.getByRole("tab", { name: "Inventory analytics", exact: true }).click();
  const panel = page.getByRole("tabpanel", { name: "Inventory analytics", exact: true });
  const period = panel.getByRole("combobox", { name: "Sales period", exact: true });
  await period.click();
  await page.getByRole("option", { name: "All time", exact: true }).click();
  await expect(period).toContainText("All time");
  const inventoryChart = panel.getByRole("list", { name: "Revenue over time", exact: true });
  await expect(inventoryChart).toBeVisible();
  await page.evaluate(() => {
    const kept = window as unknown as { analyticsInventory?: { panel?: Element; chart?: Element } };
    kept.analyticsInventory = {
      panel: document.querySelector('main [role="tabpanel"]') ?? undefined,
      chart: document.querySelector('main [role="list"][aria-label="Revenue over time"]') ?? undefined,
    };
  });

  await openPage(page, phone, "Today");
  await expect(page.getByRole("heading", { level: 1, name: "Today", exact: true })).toBeVisible();
  await expect(page.getByRole("tabpanel", { name: "Inventory analytics", exact: true })).toHaveCount(0);

  await openPage(page, phone, "Analytics");
  await expect(panel.getByRole("combobox", { name: "Sales period", exact: true })).toContainText("All time");
  await expect(inventoryChart).toBeVisible();
  const inventoryKept = await page.evaluate(() => {
    const kept = window as unknown as { analyticsInventory?: { panel?: Element; chart?: Element } };
    const currentPanel = document.querySelector('main [role="tabpanel"]');
    const currentChart = document.querySelector('main [role="list"][aria-label="Revenue over time"]');
    return Boolean(
      kept.analyticsInventory?.panel && kept.analyticsInventory.panel === currentPanel && kept.analyticsInventory.panel.isConnected
      && kept.analyticsInventory.chart && kept.analyticsInventory.chart === currentChart && kept.analyticsInventory.chart.isConnected,
    );
  });
  expect(inventoryKept).toBe(true);
});

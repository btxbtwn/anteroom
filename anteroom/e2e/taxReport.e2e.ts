import { expect, test } from "./fixtures";

test("shows the tax summary, reconciles a 1099-K and exports CSV", async ({ page, request, phone }, info) => {
  expect((await (await request.get("/api/status")).json()).sandbox, "Use only the offline sandbox").toBe(true);
  await page.goto("/");
  if (phone) {
    await page.getByRole("button", { name: "Open navigation" }).first().click();
    await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Analytics", exact: true }).click();
  } else {
    await page.getByRole("button", { name: "Analytics", exact: true }).click();
  }
  await page.getByRole("tab", { name: "Tax", exact: true }).click();
  const tax = page.getByRole("tabpanel", { name: "Tax", exact: true });
  await expect(tax.getByRole("heading", { name: "Tax summary", exact: true })).toBeVisible();
  await expect(tax.getByText("1099-K reconciliation")).toBeVisible();
  await expect(tax.getByText(/This summary is for planning only/)).toBeVisible();

  await tax.getByLabel("1099-K gross amount for eBay").fill("1.00");
  await expect(tax.getByText(/1099-K is (higher|lower) by/).first()).toBeVisible();

  const download = page.waitForEvent("download");
  await tax.getByRole("button", { name: "Export CSV" }).click();
  expect((await download).suggestedFilename()).toBe("tax-report.csv");

  const name = `tax-summary-${info.project.name}`;
  const path = info.outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true, animations: "disabled" });
  await info.attach(name, { path, contentType: "image/png" });
});

import { expect, recordSale, test } from "./fixtures";

test("records a return, restocks the item, and shows return counts", async ({ page, request, phone, createConversation }, info) => {
  const title = `E2E return ${info.project.name} ${Date.now()}`;
  const created = await createConversation({ title, notes: "" });
  expect(created.ok()).toBe(true);
  const { id } = await created.json();
  await recordSale(request, id, {
    marketplace: "ebay", item_revenue: "40", item_cost: "5", fees: "2", shipping_cost: "4",
  });
  await page.goto("/");
  if (phone) {
    await page.getByRole("button", { name: "Open navigation" }).first().click();
    await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Analytics", exact: true }).click();
    await page.getByRole("button", { name: "Filters" }).click();
  } else {
    await page.getByRole("button", { name: "Analytics", exact: true }).click();
  }
  await page.getByRole("searchbox", { name: "Search sales" }).fill(title);
  const panel = page.getByRole("tabpanel", { name: "Sales records", exact: true });
  const row = panel.getByRole("listitem").filter({ hasText: title });
  await expect(row.getByText(title, { exact: true })).toBeVisible();
  await row.getByRole("button", { name: "Record return", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Record return" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("combobox", { name: "Return reason" }).click();
  await page.getByRole("option", { name: "Damaged", exact: true }).click();
  await dialog.getByLabel("Refund total").fill("40");
  await dialog.getByLabel("Return shipping cost").fill("6");
  await dialog.getByLabel("Returned condition").fill("Stained");
  await dialog.getByLabel("Return note").fill("Returned after delivery");
  const dialogName = `return-dialog-${info.project.name}`;
  const dialogPath = info.outputPath(`${dialogName}.png`);
  await page.screenshot({ path: dialogPath, fullPage: true, animations: "disabled" });
  await info.attach(dialogName, { path: dialogPath, contentType: "image/png" });
  await dialog.getByRole("button", { name: "Record return", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(row.getByText("Return recorded: Damaged · restocked", { exact: true })).toBeVisible();
  await expect(panel.getByText(/1 return recorded \(Damaged 1\)/)).toBeVisible();

  const name = `return-recorded-${info.project.name}`;
  const path = info.outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true, animations: "disabled" });
  await info.attach(name, { path, contentType: "image/png" });
});

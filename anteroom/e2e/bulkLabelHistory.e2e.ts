import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, openListing, test } from "./fixtures";

test("bulk listing shows full label history dropdown on click and omits retired Box field", async ({ page, phone, request, createConversation }, info) => {
  const suffix = crypto.randomUUID().slice(0, 6);
  const recentLabel = `Bin-${suffix}`;
  const itemLabel = `Rack-${suffix}`;
  const expenseLabel = `Raghouse-${suffix}`;
  const anchorTitle = `Anchor ${suffix}`;
  const anchorResp = await createConversation({
    title: anchorTitle,
    notes: JSON.stringify({ vendooLabels: itemLabel }),
  });
  expect(anchorResp.ok(), await anchorResp.text()).toBe(true);
  const expResp = await request.post("/api/business-expenses", {
    data: {
      incurred_date: "2026-12-01",
      amount_cents: 4000,
      currency: "USD",
      category: "inventory_purchases",
      vendor: "Raghouse",
      description: `Lot ${suffix}`,
      label: expenseLabel,
    },
  });
  expect(expResp.ok(), await expResp.text()).toBe(true);
  const createdExpense = await expResp.json();
  await request.put("/api/settings/ui", {
    data: { remember_labels: [recentLabel], restore_labels: [recentLabel] },
  });

  const directory = await mkdtemp(join(tmpdir(), "bulk-labels-"));
  try {
    await openListing(page, phone, anchorTitle);
    if (phone) await page.getByRole("tab", { name: "Listing" }).click();

    const jpeg = await page.evaluate(() => {
      const canvas = document.createElement("canvas");
      canvas.width = 400;
      canvas.height = 400;
      const ctx = canvas.getContext("2d")!;
      ctx.fillStyle = "#8a9a86";
      ctx.fillRect(0, 0, 400, 400);
      return canvas.toDataURL("image/jpeg").split(",")[1]!;
    });
    const photo = Buffer.from(jpeg, "base64");
    for (const folderName of [`Jacket ${suffix}`, `Tee ${suffix}`]) {
      const folder = join(directory, folderName);
      await mkdir(folder);
      await writeFile(join(folder, "01.jpg"), photo);
    }

    await page.locator("input[webkitdirectory]").setInputFiles(directory);
    const dialog = page.getByRole("dialog", { name: "Set details for 2 listings" });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByLabel("Box")).toHaveCount(0);

    const labelsField = dialog.getByRole("combobox", { name: "Labels", exact: true });
    await labelsField.click();

    const listbox = dialog.getByRole("listbox");
    await expect(listbox).toBeVisible();
    await expect(listbox.getByRole("option", { name: recentLabel, exact: true })).toBeVisible();
    await expect(listbox.getByRole("option", { name: itemLabel, exact: true })).toBeVisible();
    await expect(listbox.getByRole("option", { name: expenseLabel, exact: true })).toBeVisible();

    await page.screenshot({ path: info.outputPath("bulk-labels-dropdown.png"), animations: "disabled" });

    // Pick the expense-linked label and verify the auto-COG hint appears.
    await listbox.getByRole("option", { name: expenseLabel, exact: true }).click();
    await expect(labelsField.locator("..").getByRole("button", { name: `Remove ${expenseLabel} from this item` })).toBeVisible();
    await expect(dialog.getByText(new RegExp(`auto-calculate from ${expenseLabel}`))).toBeVisible();

    // Escape closes the dropdown first without closing the bulk listing dialog.
    await labelsField.press("Escape");
    await expect(listbox).toBeHidden();
    await expect(dialog).toBeVisible();

    await dialog.getByRole("button", { name: "Cancel bulk upload" }).click();
    await expect(dialog).toBeHidden();
  } finally {
    await request.delete(`/api/business-expenses/${createdExpense.id}?expected_revision=${createdExpense.revision}`);
    await rm(directory, { recursive: true, force: true });
  }
});

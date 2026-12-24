import { expect, showStatusTab, test } from "./fixtures";

test("flag listings for edit, add a reason, and clear a selection", async ({ page, phone, request, createConversation }, info) => {
  test.setTimeout(90_000);
  const prefix = `Follow-up ${Date.now()}`;
  const first = `${prefix} jeans`;
  const second = `${prefix} coat`;
  const ids: string[] = [];
  for (const title of [first, second]) {
    const response = await createConversation({ title, notes: "" });
    expect(response.ok()).toBe(true);
    ids.push((await response.json()).id);
  }
  const openInventory = async () => {
    if (phone) {
      await page.getByRole("button", { name: "Open navigation" }).click();
      await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Inventory" }).click();
    }
    await showStatusTab(page, "Draft");
    await page.getByRole("searchbox", { name: /^Search listings/ }).fill(prefix);
  };
  const readReason = async (id: string) =>
    (await (await request.get(`/api/conversations/${id}`)).json()).edit_flag_reason;
  await page.goto("/");
  await openInventory();
  const list = page.getByRole("list", { name: "Listings" });
  const firstLink = list.getByRole("link", { name: first, exact: true });
  const secondLink = list.getByRole("link", { name: second, exact: true });
  await expect(secondLink).toBeVisible();
  if (phone) {
    await page.getByRole("button", { name: `Actions for ${first}` }).click();
    await page.getByRole("menuitem", { name: "Flag for edit", exact: true }).click();
    await expect(list.getByRole("img", { name: "Flagged for edit", exact: true })).toBeVisible();
    await page.getByRole("button", { name: `Actions for ${first}` }).click();
    await page.getByRole("menuitem", { name: "Edit flag reason" }).click();
  } else {
    await firstLink.hover();
    await page.getByRole("button", { name: `Flag for edit: ${first}` }).click();
    await list.getByRole("button", { name: "Edit flag reason" }).click();
  }
  await page.getByLabel("Reason (optional)").fill("Fix pictures and check SKU");
  await page.getByRole("button", { name: "Save reason" }).click();
  await expect.poll(() => readReason(ids[0]!)).toBe("Fix pictures and check SKU");
  await page.getByRole("button", { name: /^Filters/ }).first().click();
  await page.getByRole("menuitemcheckbox", { name: /^Flagged for edit/ }).click();
  await page.keyboard.press("Escape");
  await expect(firstLink).toBeVisible();
  await expect(secondLink).toHaveCount(0);
  const screenshot = { path: info.outputPath("flagged-inventory.png") };
  if (phone) {
    await page.screenshot(screenshot);
  } else {
    await page.mouse.move(5, 5);
    await page.getByRole("complementary", { name: "Listings" }).screenshot(screenshot);
  }

  await page.reload();
  await openInventory();
  await expect(firstLink).toBeVisible();
  await expect(secondLink).toHaveCount(0);
  const bar = page.getByRole("region", { name: "Bulk listing actions" });
  await page.getByRole("button", { name: "Select listings", exact: true }).click();
  await bar.getByRole("button", { name: "Select all", exact: true }).click();
  await bar.getByRole("button", { name: "Edit fields" }).click();
  const editDialog = page.getByRole("dialog", { name: "Edit 1 listings" });
  await expect(editDialog).toBeVisible();
  await editDialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(bar).toHaveCount(0);
  await page.getByRole("button", { name: "Remove Flagged for edit filter" }).click();
  await expect(secondLink).toBeVisible();
  await page.getByRole("button", { name: "Select listings", exact: true }).click();
  await list.getByRole("checkbox", { name: `Select ${first}`, exact: true }).click();
  await list.getByRole("checkbox", { name: `Select ${second}`, exact: true }).click();
  await bar.getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: "Flag for edit", exact: true }).click();
  await expect.poll(() => readReason(ids[1]!)).toBe("");
  await expect.poll(() => readReason(ids[0]!)).toBe("Fix pictures and check SKU");
  await expect(bar.getByRole("button", { name: "Edit fields" })).toBeEnabled();
  await bar.getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: "Clear edit flags" }).click();
  await expect.poll(() => Promise.all(ids.map(readReason))).toEqual([null, null]);
});

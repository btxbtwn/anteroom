import { expect, openListing, test } from "./fixtures";

test("attaches an inventory purchase expense to a label and recalculates item COG", async ({ page, phone, request, createConversation }, info) => {
  const suffix = crypto.randomUUID().slice(0, 8);
  const label = `InPersonThrifting${suffix}`;
  const titleA = `Thrift Jacket ${suffix}`;
  const titleB = `Thrift Shirt ${suffix}`;
  const description = `Goodwill haul ${suffix}`;

  const createdA = await createConversation({ title: titleA, notes: JSON.stringify({ vendooLabels: label }) });
  expect(createdA.ok(), await createdA.text()).toBe(true);
  const createdB = await createConversation({ title: titleB, notes: JSON.stringify({ vendooLabels: label }) });
  expect(createdB.ok(), await createdB.text()).toBe(true);

  let createdExpense: { id: string; revision: number } | null = null;
  try {
    // 1) Open Analytics -> Expenses and log a $12.80 inventory_purchases expense attached to our label.
    await page.goto("/");
    if (phone) {
      await page.getByRole("button", { name: "Open navigation" }).click();
      await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Analytics", exact: true }).click();
    } else {
      await page.getByRole("button", { name: "Analytics", exact: true }).click();
    }
    await page.getByRole("tab", { name: "Expenses", exact: true }).click();
    const expenses = page.getByRole("tabpanel", { name: "Expenses", exact: true });
    await expenses.getByRole("button", { name: "Add expense" }).click();

    await expenses.getByRole("combobox", { name: "Category", exact: true }).click();
    await page.getByRole("option", { name: "Inventory purchases", exact: true }).click();
    await expenses.getByLabel("Inventory label (optional)", { exact: true }).fill(label);
    await expenses.getByLabel("Amount", { exact: true }).fill("12.80");
    await expenses.getByLabel("Description", { exact: true }).fill(description);
    await expenses.getByRole("button", { name: "Save expense" }).click();

    await expect(expenses.getByText(description, { exact: true })).toBeVisible();
    const poolSection = expenses.getByRole("region", { name: "Label cost pools" });
    await expect(poolSection).toBeVisible();
    await expect(poolSection.getByText(label, { exact: true })).toBeVisible();
    await expect(poolSection.getByText("$6.40/item")).toBeVisible();
    await expect(poolSection.getByText(/2 items/)).toBeVisible();
    await page.screenshot({ path: info.outputPath("expenses-label-pool.png"), animations: "disabled" });

    const listResp = await request.get(`/api/business-expenses?start=2020-01-01&end=2099-12-31&label=${encodeURIComponent(label)}`);
    const matching = await listResp.json();
    if (Array.isArray(matching) && matching[0]) {
      createdExpense = { id: matching[0].id, revision: matching[0].revision };
    }

    // 2) Verify Analytics -> Inventory analytics shows Expense-linked labels with spent and live $/item.
    await page.getByRole("tab", { name: "Inventory analytics", exact: true }).click();
    const analytics = page.getByRole("tabpanel", { name: "Inventory analytics", exact: true });
    const linkedLabels = analytics.getByRole("region", { name: "Expense-linked labels" });
    await expect(linkedLabels.getByText(label, { exact: true })).toBeVisible();
    await expect(linkedLabels.getByText(/\$6\.40\/item/)).toBeVisible();
    await expect(linkedLabels.getByText(/\$12\.80 spent/)).toBeVisible();
    await linkedLabels.scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath("analytics-label-pools.png"), animations: "disabled" });

    // 3) Open item A and confirm Item Details displays the derived COG from the label.
    await openListing(page, phone, titleA);
    if (phone) {
      const listingTab = page.getByRole("tab", { name: "Listing", exact: true });
      if (await listingTab.isVisible()) await listingTab.click();
    }
    const autoCog = page.getByText(`$6.40 · auto from ${label}`, { exact: true });
    await expect(autoCog).toBeVisible();
    await autoCog.scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath("item-details-auto-cog.png"), animations: "disabled" });

    // 4) Enter a manual COG override ($8.80) in More details -> Cost as a seller would,
    //    and confirm the remaining item B recalculates immediately to ($12.80 - $8.80) / 1 = $4.00/item!
    const moreDetails = page.getByRole("button", { name: /More details/ });
    if (await moreDetails.getAttribute("aria-expanded") !== "true") {
      await moreDetails.click();
    }
    const costInput = page.getByLabel("Cost", { exact: true });
    await expect(costInput).toHaveAttribute("placeholder", "6.40");
    await costInput.fill("8.80");
    await costInput.blur();

    await expect(page.getByText(new RegExp(`Manual cost \\$8\\.80 overrides ${label}`))).toBeVisible();
    await expect(page.getByText(/\$4\.00\/item for other items/)).toBeVisible();
  } finally {
    if (createdExpense) {
      await request.delete(`/api/business-expenses/${createdExpense.id}?expected_revision=${createdExpense.revision}`);
    }
  }
});

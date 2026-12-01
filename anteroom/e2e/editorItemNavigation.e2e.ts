import { expect, showStatusTab, test, titleBox } from "./fixtures";

test("editor previous/next controls and shortcuts walk the sidebar tab and search", async ({
  page,
  phone,
  createConversation,
}, info) => {
  const token = `Pager${info.project.name.replace(/[^a-z0-9]/gi, "")}${Date.now()}`;
  const titles = [`${token} One`, `${token} Two`, `${token} Three`];
  for (const title of titles) {
    const res = await createConversation({ title, notes: "" });
    expect(res.ok()).toBe(true);
  }

  await page.goto("/");
  if (phone) {
    await page.getByRole("button", { name: "Open navigation" }).click();
    await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Inventory" }).click();
  }

  await showStatusTab(page, "Draft");
  await page.getByRole("searchbox", { name: /^Search listings/ }).fill(token);

  const list = page.getByRole("list", { name: "Listings" });
  await expect(list.getByRole("link")).toHaveCount(3, { timeout: 15_000 });
  const orderedTitles = await list.getByRole("link").evaluateAll((links) =>
    links.map((link) => link.textContent?.trim() || ""),
  );
  expect(orderedTitles).toHaveLength(3);

  // Open the first matching draft from the filtered sidebar.
  await list.getByRole("link", { name: orderedTitles[0], exact: true }).click();

  const nav = page.getByRole("group", { name: "Item navigation" });
  const prevBtn = nav.getByRole("button", { name: "Previous item" });
  const nextBtn = nav.getByRole("button", { name: "Next item" });
  await expect(prevBtn).toBeVisible();
  await expect(prevBtn).toBeDisabled();
  await expect(nextBtn).toBeEnabled();

  if (phone) {
    const prevBox = await prevBtn.boundingBox();
    const nextBox = await nextBtn.boundingBox();
    expect(prevBox!.width).toBeGreaterThanOrEqual(44);
    expect(prevBox!.height).toBeGreaterThanOrEqual(44);
    expect(nextBox!.width).toBeGreaterThanOrEqual(44);
    expect(nextBox!.height).toBeGreaterThanOrEqual(44);
    await expect(page.locator("[data-mobile-title]")).toHaveText(orderedTitles[0]);
  } else {
    await expect(nav).toContainText("1 / 3");
    await expect(page.locator("header.workspace-topbar")).toContainText(orderedTitles[0]);
  }

  // Step forward with the Next button through the filtered list.
  await nextBtn.click();
  await expect(prevBtn).toBeEnabled();
  await expect(nextBtn).toBeEnabled();
  if (phone) {
    await expect(page.locator("[data-mobile-title]")).toHaveText(orderedTitles[1]);
  } else {
    await expect(nav).toContainText("2 / 3");
    await expect(page.locator("header.workspace-topbar")).toContainText(orderedTitles[1]);
  }

  await nextBtn.click();
  await expect(prevBtn).toBeEnabled();
  await expect(nextBtn).toBeDisabled();
  if (phone) {
    await expect(page.locator("[data-mobile-title]")).toHaveText(orderedTitles[2]);
  } else {
    await expect(nav).toContainText("3 / 3");
    await expect(page.locator("header.workspace-topbar")).toContainText(orderedTitles[2]);
  }

  // Step back with Previous button.
  await prevBtn.click();
  if (phone) {
    await expect(page.locator("[data-mobile-title]")).toHaveText(orderedTitles[1]);
  } else {
    await expect(nav).toContainText("2 / 3");
  }

  // Typing j/k in an editor input must never trigger item navigation.
  const titleInput = await titleBox(page, phone);
  await expect(titleInput).toBeVisible();
  const urlBeforeTyping = page.url();
  await titleInput.click();
  await titleInput.type("jk");
  await expect(page).toHaveURL(urlBeforeTyping);
  // Restore title before blurring so the search filter still matches it.
  await titleInput.fill(orderedTitles[1]);
  await titleInput.blur();

  if (!phone) {
    // Keyboard shortcuts (j / k / Alt+ArrowUp / Alt+ArrowDown) step while outside inputs.
    await page.keyboard.press("j");
    await expect(nav).toContainText("3 / 3");
    await page.keyboard.press("k");
    await expect(nav).toContainText("2 / 3");
    await page.keyboard.press("Alt+ArrowUp");
    await expect(nav).toContainText("1 / 3");
    await page.keyboard.press("Alt+ArrowDown");
    await expect(nav).toContainText("2 / 3");

    // Collapsing the sidebar preserves the active tab and search for prev/next.
    await page.getByRole("button", { name: "Hide listings" }).click();
    await expect(nav).toContainText("2 / 3");
    await nextBtn.click();
    await expect(nav).toContainText("3 / 3");
    await expect(page.locator("header.workspace-topbar")).toContainText(orderedTitles[2]);
  }
});

import { createListing, expect, openListing, test } from "./fixtures";
import { openForm } from "./marketplaceRail";

test("the pinned validation summary takes a delisted Depop draft to Size", async ({ page, phone, request }, info) => {
  await page.emulateMedia({ colorScheme: phone ? "dark" : "light" });
  const title = `Depop size to fix ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  try {
    const saved = await request.put(`/api/conversations/${id}/listing`, { data: { expected_revision_id: "", listing: {
      title, description: "Black cotton T-shirt", price: 25, quantity: 1,
      direct_category_ids: { depop: "menswear_tshirts" },
      depop_specifics: { size: "", parcelSize: "", condition: "used_good" },
    } } });
    expect(saved.ok(), await saved.text()).toBe(true);
    await page.route(`**/api/conversations/${id}/marketplace-listings`, route => route.fulfill({ json: {
      depop: { listing_id: "previous", state: "deleted", sold_here: false },
    } }));
    await openListing(page, phone, title);
    if (phone) await page.getByRole("tab", { name: "Listing", exact: true }).click();
    await openForm(page, phone, "Depop");

    const summary = page.getByRole("region", { name: "Depop validation" });
    const disclosure = summary.getByRole("button", { name: /to review/ });
    const fix = summary.getByRole("button", { name: "Fix Garment size", exact: true });
    const fixWithAnt = summary.getByRole("button", { name: "Fix with Ant", exact: true });
    const fixAllWithAnt = summary.getByRole("button", { name: "Fix all with Ant", exact: true });
    const message = "Choose a clothing size for this Depop category.";
    await expect(summary.getByText(message, { exact: true })).toBeInViewport();
    await expect(fixAllWithAnt).toBeEnabled();
    await expect(fixWithAnt).toHaveCount(2);
    await expect(fix).toBeEnabled();

    if (phone) await fix.tap();
    else {
      await fix.focus();
      await fix.press("Enter");
    }
    const form = page.getByRole("group", { name: "Depop listing fields" });
    const size = form.getByRole("combobox", { name: /^Size\b/ });
    await expect(size).toBeFocused();
    await expect(size).toBeInViewport({ ratio: 1 });
    await expect(form.getByText(message, { exact: true })).toBeInViewport();
    await expect(fix).toBeInViewport();
    await page.screenshot({ path: info.outputPath("validation-summary.png") });
    await page.emulateMedia({ colorScheme: phone ? "light" : "dark" });
    await expect.poll(() => page.locator("html").evaluate((node) => node.classList.contains("dark"))).toBe(!phone);
    await page.screenshot({ path: info.outputPath("validation-summary-alternate-theme.png") });

    await disclosure.click();
    await expect(disclosure).toHaveAttribute("aria-expanded", "false");
    await size.fill("M");
    await page.getByRole("option", { name: "M", exact: true }).click({ timeout: 5_000 });
    await expect(form.getByText(message, { exact: true })).toHaveCount(0);
    await expect(disclosure).toHaveText("1 issue to review");
    await expect(disclosure).toHaveAttribute("aria-expanded", "false");
    await disclosure.click();
    await expect(summary.getByText(message, { exact: true })).toHaveCount(0);
    await expect(fix).toHaveCount(0);
    await expect(summary.getByRole("button", { name: "Fix Package size" })).toBeVisible();
    await expect(fixAllWithAnt).toHaveCount(0);
    await expect(fixWithAnt).toHaveCount(1);
    await expect(fixWithAnt).toBeEnabled();

    const [reply] = await Promise.all([
      page.waitForResponse((response) => response.url().endsWith(`/api/conversations/${id}/messages`)
        && response.request().method() === "POST"),
      fixWithAnt.click(),
    ]);
    expect(reply.ok()).toBe(true);
    expect(reply.request().postDataJSON().text).toContain("Depop needs a package size.");
    const assistant = phone ? page.getByRole("tab", { name: "Ant", exact: true })
      : page.getByRole("region", { name: "Listing chat" });
    if (phone) await expect(assistant).toHaveAttribute("aria-selected", "true");
    const avatar = assistant.locator(".ant-avatar");
    await expect(avatar).toBeVisible();
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await expect(avatar).toHaveCSS("animation-name", /^ant-avatar-(dance|hop)$/);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expect(avatar).toHaveCSS("animation-name", "none");
    await page.screenshot({ path: info.outputPath("ant-avatar.png") });
  } finally {
    await expect.poll(async () => {
      const activity = await request.get(`/api/conversations/${id}/activity`);
      return (await activity.json()).busy;
    }, { message: "Wait for Ant to finish using the sandbox draft" }).toBe(false);
    await request.delete(`/api/conversations/${id}`);
  }
});

test("Edit on a marketplace refusal focuses that field's input", async ({ page, phone, request }, info) => {
  const title = `Error field focus ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  try {
    const saved = await request.put(`/api/conversations/${id}/listing`, { data: { expected_revision_id: "", listing: {
      title, description: "Private test", price: 25, quantity: 1,
    } } });
    expect(saved.ok(), await saved.text()).toBe(true);
    // No marketplace request leaves the browser: the status is answered here.
    await page.route(`**/api/conversations/${id}/native-marketplaces**`, async route => {
      if (new URL(route.request().url()).pathname.endsWith("/native-marketplaces")) {
        await route.fulfill({ json: { poshmark: { state: "not_saved", running: false, error_code: "missing_fields",
          error: "Poshmark needs a better title.", error_fields: [{ field: "title", message: "Title is too short." }] } } });
      } else await route.continue();
    });
    await openListing(page, phone, title);
    await openForm(page, phone, "Poshmark");
    await page.getByRole("button", { name: "Fix Title", exact: true }).first().click();
    await expect(page.getByRole("textbox", { name: "Title *", exact: true })).toBeFocused();
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

test("a refusal matching a review issue appears only in the upper header with Fix with Ant beside Fix <field>", async ({ page, phone, request }, info) => {
  const title = `Single header issue ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  try {
    const saved = await request.put(`/api/conversations/${id}/listing`, { data: { expected_revision_id: "", listing: {
      title, description: "Outdoor windbreaker jacket", price: 17, quantity: 1,
      direct_category_ids: { depop: "menswear_tshirts" },
      depop_specifics: { size: "", parcelSize: "under_1lb", condition: "used_good" },
    } } });
    expect(saved.ok(), await saved.text()).toBe(true);
    const rev = (await saved.json()).current_revision_id;
    const gapMessage = "Choose a clothing size for this Depop category.";
    const depopReply = "Size is missing. Select a valid size and try again.";
    await page.route(`**/api/conversations/${id}/native-marketplaces**`, async route => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith("/preflight")) {
        await route.fulfill({ json: { revision_id: rev, marketplaces: {
          depop: { ready: false, gaps: [{ field: "depop_specifics.size", message: gapMessage, blocking: true }],
            missing: [{ field: "depop_specifics.size", label: "Size", message: gapMessage }] },
        } } });
      } else if (path.endsWith("/native-marketplaces")) {
        await route.fulfill({ json: { depop: { state: "not_saved", running: false, error_code: "missing_fields",
          error: gapMessage, marketplace_message: depopReply,
          error_fields: [{ field: "depop_specifics.size", message: gapMessage }] } } });
      } else await route.continue();
    });
    await openListing(page, phone, title);
    if (phone) await page.getByRole("tab", { name: "Listing", exact: true }).click();
    await openForm(page, phone, "Depop");

    const summary = page.getByRole("region", { name: "Depop validation" });
    const pane = page.locator('[data-marketplace-pane="depop"]');
    await expect(summary.getByRole("button", { name: "1 issue to review" })).toBeVisible();
    await expect(summary.getByText(gapMessage, { exact: true })).toBeVisible();
    await expect(summary.getByText(`Depop said: ${depopReply}`, { exact: true })).toBeVisible();
    const issueRow = summary.locator("li").first();
    await expect(issueRow.getByRole("button")).toHaveText(["Fix Garment size", "Fix with Ant"]);

    await expect(pane.getByText(/Depop said:/)).toHaveCount(0);
    await expect(pane.getByRole("button", { name: "Edit Size", exact: true })).toHaveCount(0);
    await expect(pane.getByRole("button", { name: "Fix with Ant", exact: true })).toHaveCount(0);
    await page.screenshot({ path: info.outputPath("review-issue-header-only.png") });
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

import { createListing, expect, showStatusTab, test } from "./fixtures";

test("Select mode keeps every action off until a listing is picked, and only Delete is destructive", async ({ page, phone, request }, info) => {
  test.setTimeout(90_000);
  const title = `Bulk select ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  try {
    await page.goto("/");
    if (phone) {
      await page.getByRole("button", { name: "Open navigation" }).click();
      await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Inventory" }).click();
    }
    await showStatusTab(page, "Draft");
    await page.getByRole("button", { name: "Select listings", exact: true }).click();
    const bar = page.getByRole("region", { name: "Bulk listing actions" });
    await expect(bar.getByRole("status")).toHaveText("0 selected");
    for (const name of ["Marketplaces", "Edit fields", "Mark down", "Copy items", "More"]) {
      await expect(bar.getByRole("button", { name, exact: true })).toBeDisabled();
    }
    await info.attach("bulk-none-selected.png", { body: await page.screenshot(), contentType: "image/png" });

    await page.getByRole("list", { name: "Listings" }).getByRole("checkbox", { name: `Select ${title}`, exact: true }).click();
    await expect(bar.getByRole("status")).toHaveText("1 selected");
    await bar.getByRole("button", { name: "More", exact: true }).click();
    const remove = page.getByRole("menuitem", { name: "Delete…", exact: true });
    await expect(remove).toBeVisible();
    // Delete is the menu's destructive item; Regenerate is an ordinary one.
    await expect(remove).toHaveAttribute("data-variant", "destructive");
    await expect(page.getByRole("menuitem", { name: "Regenerate…", exact: true })).not.toHaveAttribute("data-variant", "destructive");
    await info.attach("bulk-more-menu.png", { body: await page.screenshot(), contentType: "image/png" });
    await page.keyboard.press("Escape");
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

test("bulk marketplace text reports saved and skipped fields when preview fails", async ({ page, phone, request }, info) => {
  const title = `Marketplace text ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  try {
    await page.route(`**/api/listings/bulk-edit/marketplace-text/${id}`, route => route.fulfill({
      json: { conversation_id: id, revision_id: "saved",
        changes: [{ marketplace: "ebay", field: "title", old: title, new: "New title" }],
        skipped: [{ marketplace: "ebay", field: "description", reason: "No text returned" }] },
    }));
    await page.route("**/api/listings/marketplace-actions/preview", route =>
      route.fulfill({ status: 409, json: { detail: "Could not preview the marketplace action" } }));
    await page.goto("/");
    if (phone) {
      await page.getByRole("button", { name: "Open navigation" }).click();
      await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Inventory" }).click();
    }
    await showStatusTab(page, "Draft");
    await page.getByRole("button", { name: "Select listings", exact: true }).click();
    await page.getByRole("list", { name: "Listings" }).getByRole("checkbox", { name: `Select ${title}`, exact: true }).click();
    await page.getByRole("region", { name: "Bulk listing actions" }).getByRole("button", { name: "Marketplaces", exact: true }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("checkbox", { name: "eBay", exact: true }).click();
    await dialog.getByText("Write with AI", { exact: true }).click();
    await dialog.getByRole("button", { name: "Review items" }).click();
    await expect(dialog.getByText("Could not preview the marketplace action", { exact: true })).toBeVisible();
    await expect(dialog.getByText("Marketplace text: 1 item updated in Anteroom")).toBeVisible();
    await expect(dialog.getByText("1 field skipped", { exact: false })).toBeVisible();
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

test("selection survives hiding the sidebar and a running batch stays visible with Stop", async ({ page, phone, request }, info) => {
  test.setTimeout(90_000);
  const suffix = `${info.project.name} ${Date.now()}`;
  const titles = [`Bulk hide first ${suffix}`, `Bulk hide second ${suffix}`, `Bulk hide viewer ${suffix}`];
  const ids = await Promise.all(titles.map((title) => createListing(request, title)));
  let releaseGenerate!: () => void;
  const held = new Promise<void>((resolve) => { releaseGenerate = resolve; });
  const started = new Set<string>();
  await page.route("**/api/conversations/*/generate", async (route) => {
    const id = new URL(route.request().url()).pathname.split("/")[3]!;
    started.add(id);
    await held;
    await route.fulfill({ contentType: "text/event-stream", body: 'data: {"title":"Saved test draft"}\n\ndata: [DONE]\n\n' });
  });
  try {
    await page.goto("/");
    if (phone) {
      await page.getByRole("button", { name: "Open navigation" }).click();
      await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Inventory" }).click();
    }
    await showStatusTab(page, "Draft");
    await page.getByRole("button", { name: "Select listings", exact: true }).click();
    const list = page.getByRole("list", { name: "Listings" });
    await list.getByRole("checkbox", { name: `Select ${titles[0]}`, exact: true }).click();
    await list.getByRole("checkbox", { name: `Select ${titles[1]}`, exact: true }).click();
    const bar = page.getByRole("region", { name: "Bulk listing actions" });
    await expect(bar.getByRole("status")).toHaveText("2 selected");

    if (!phone) {
      await page.getByRole("button", { name: "Hide listings" }).click();
      await expect(page.getByRole("complementary", { name: "Listings" })).toBeHidden();
      // Escape outside the hidden sidebar must not clear the saved selection.
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Show listings" }).click();
      await expect(bar.getByRole("status")).toHaveText("2 selected");
      await expect(list.getByRole("checkbox", { name: `Deselect ${titles[0]}`, exact: true })).toBeChecked();
      await expect(list.getByRole("checkbox", { name: `Deselect ${titles[1]}`, exact: true })).toBeChecked();
    }

    await bar.getByRole("button", { name: "More", exact: true }).click();
    await page.getByRole("menuitem", { name: "Regenerate…", exact: true }).click();
    await page.getByRole("button", { name: "Rewrite 2", exact: true }).click();
    await expect.poll(() => started.size).toBeGreaterThan(0);

    if (phone) {
      await list.getByRole("link", { name: titles[2], exact: true }).click();
    } else {
      await page.getByRole("button", { name: "Hide listings" }).click();
      await expect(page.getByRole("complementary", { name: "Listings" })).toBeHidden();
    }

    const banner = page.getByRole("region", { name: "Bulk action progress" });
    await expect(banner).toBeVisible();
    await expect(banner.getByRole("status")).toContainText(/Rewriting /);
    const stop = banner.getByRole("button", { name: "Stop batch", exact: true });
    await expect(stop).toBeEnabled();
    await info.attach("bulk-hidden-banner.png", { body: await page.screenshot(), contentType: "image/png" });

    await stop.click();
    await expect(banner.getByRole("button", { name: "Finishing…", exact: true })).toBeDisabled();
    await expect(banner.getByRole("status")).toContainText(/^Finishing /);

    releaseGenerate();
    await expect(banner).toBeHidden({ timeout: 30_000 });
  } finally {
    releaseGenerate();
    await page.unrouteAll({ behavior: "wait" });
    for (const id of ids) await request.delete(`/api/conversations/${id}`);
  }
});

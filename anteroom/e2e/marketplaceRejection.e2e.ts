import { createListing, expect, openListing, test, titleBox } from "./fixtures";
import { openForm } from "./marketplaceRail";

test("a marketplace rejection leaves the form editable and List available for retry", async ({ page, phone, request }, info) => {
  const title = `Marketplace rejection ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  const category = "01008c10d97b4e1245005764/04008c10d97b4e1245005764/18009813d97b4e3995005764";
  let attempts = 0;
  let rejected = false;
  try {
    const saved = await request.put(`/api/conversations/${id}/listing`, { data: { expected_revision_id: "", listing: {
      title, description: "Private test", price: 25, quantity: 1, direct_category_ids: { poshmark: category },
      poshmark_specifics: { multiItem: false, sizeSystem: "us", inventoryRows: [
        { sizeSetId: "custom", sizeId: "Old size", quantity: 1, sku: "" },
      ] },
    } } });
    expect(saved.ok(), await saved.text()).toBe(true);
    const status = () => rejected ? { poshmark: { state: "not_saved", running: false, error_code: "missing_fields",
      error: "Poshmark rejected the size.", marketplace_message: "Please select a valid size.",
      error_fields: [{ field: "poshmark_specifics.inventoryRows", message: "Please select a valid size." }] } } : {};
    // No marketplace mutation leaves the browser. The sandbox also refuses real publication.
    await page.route(`**/api/conversations/${id}/native-marketplaces**`, async route => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith("/preflight")) {
        await route.fulfill({ json: { revision_id: (await saved.json()).current_revision_id, marketplaces: {
          poshmark: { ready: false, gaps: [{ field: "poshmark_specifics.inventoryRows", message: "Size needs review.", blocking: true }],
            missing: [{ field: "poshmark_specifics.inventoryRows", label: "Size", message: "Size needs review." }] },
        } } });
      } else if (path.endsWith("/poshmark/list")) {
        expect(route.request().method()).toBe("POST");
        expect(route.request().postDataJSON().confirm).toBe(true);
        attempts += 1;
        rejected = true;
        await route.fulfill({ json: status().poshmark });
      } else if (path.endsWith("/native-marketplaces")) {
        await route.fulfill({ json: status() });
      } else await route.continue();
    });
    await openListing(page, phone, title);
    await expect(await titleBox(page, phone)).toBeVisible();
    await openForm(page, phone, "Poshmark");
    const list = page.getByRole("button", { name: "List…", exact: true });
    await expect(list).toBeEnabled();
    await list.click();
    await page.getByRole("button", { name: "List on Poshmark", exact: true }).click();
    // Both the explanation and the marketplace's exact reply appear immediately.
    await expect(page.getByText("Poshmark rejected the size.", { exact: true })).toBeVisible();
    const said = page.getByText(/Poshmark said: Please select a valid size/);
    await expect(said).toBeVisible();
    await page.screenshot({ path: info.outputPath("marketplace-rejection.png"), fullPage: true });
    const size = page.getByRole("textbox", { name: "Custom size 1", exact: true });
    await expect(size).toBeEditable();
    await size.fill("Custom M");
    await size.blur();
    await expect.poll(async () => (await (await request.get(`/api/conversations/${id}/listing`)).json())
      .listing.poshmark_specifics.inventoryRows[0].sizeId).toBe("Custom M");
    await expect(list).toBeEnabled();
    await list.click();
    await page.getByRole("button", { name: "List on Poshmark", exact: true }).click();
    await expect.poll(() => attempts).toBe(2);
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

test("checking an unconfirmed Depop publish keeps List blocked after a 404", async ({ page, phone, request }, info) => {
  const title = `Depop publish check ${info.project.name}`;
  const id = await createListing(request, title);
  const api = `/api/conversations/${id}/native-marketplaces`;
  const draft = {
    state: "unknown", running: false, error_code: "uncertain",
    draft_url: "https://www.depop.com/sellinghub/drafts/edit/123456/",
    error: "Depop has not confirmed publishing yet. Check its result later.",
  };
  const checked = {
    ...draft, error: "Depop still has this draft. Open it in Depop’s Selling Hub to check for a listing error.",
    marketplace_message: "publish status: HTTP 404; draft: still in drafts",
  };
  let status = draft;
  const posts: string[] = [];
  try {
    const saved = await request.put(`/api/conversations/${id}/listing`, { data: { expected_revision_id: "", listing: {
      title, description: "Sandbox publish check", price: 25, quantity: 1,
    } } });
    expect(saved.ok(), await saved.text()).toBe(true);
    await page.route(`**${api}**`, async route => {
      const { pathname } = new URL(route.request().url());
      if (route.request().method() !== "GET") {
        posts.push(pathname);
        if (pathname !== `${api}/depop/check`) return route.abort();
        status = checked;
        return route.fulfill({ json: status });
      }
      return pathname === api ? route.fulfill({ json: { depop: status } }) : route.continue();
    });
    await openListing(page, phone, title);
    if (phone) await page.getByRole("tab", { name: "Listing", exact: true }).click();
    await openForm(page, phone, "Depop");
    await page.getByRole("button", { name: "Depop actions", exact: true }).last().click();
    await page.getByRole("menuitem", { name: "Check now", exact: true }).click();
    await expect(page.getByText(checked.error, { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "List…", exact: true })).toHaveCount(0);
    await expect(page.getByRole("link", { name: "View listing", exact: true })).toHaveCount(0);
    expect(posts).toEqual([`${api}/depop/check`]);
    await page.screenshot({ path: info.outputPath("depop-publish-check.png") });
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

test("raw Depop JSON errors show plain English with Edit Price and retry actions", async ({ page, phone, request }, info) => {
  const title = `Depop plain English error ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  const rawProductJson = JSON.stringify({
    active_status: "active",
    attributes: { condition: "used_good", colour: ["grey"], product_type: "jumpers" },
    brand_id: 655,
    id: 971837666,
    pictures: [{ id: 5049885141 }],
    seller: { id: 439456208, username: "shop" },
    shipping_method: { shipping_id: "USPS", parcel_size: "medium" },
    variants_all: [{ id: 19, quantity: 1, variant: "XL" }],
  });
  try {
    const saved = await request.put(`/api/conversations/${id}/listing`, { data: { expected_revision_id: "", listing: {
      title, description: "Fleece jacket", price: 16, quantity: 1,
    } } });
    expect(saved.ok(), await saved.text()).toBe(true);
    const rev = (await saved.json()).current_revision_id;
    await page.route(`**/api/conversations/${id}/marketplace-listings`, route => route.fulfill({ json: {
      depop: { listing_id: "columbia-fleece", url: "https://www.depop.com/products/columbia-fleece/", source: "anteroom", sold_here: false, state: "live" },
    } }));
    await page.route(`**/api/conversations/${id}/native-marketplaces`, route => route.fulfill({ json: {
      depop: {
        state: "published", running: false, revision_id: rev, error_code: "schema_drift",
        error: "Depop did not keep the updated price. Check the live listing.",
        marketplace_message: rawProductJson,
      },
    } }));
    await openListing(page, phone, title);
    if (phone) await page.getByRole("tab", { name: "Listing", exact: true }).click();
    await openForm(page, phone, "Depop");
    await expect(page.getByText("Depop did not keep the updated price. Check the live listing.", { exact: true })).toBeVisible();
    await expect(page.getByText(/active_status|variants_all|shipping_method/)).toHaveCount(0);
    const editPrice = page.getByRole("button", { name: "Edit Price", exact: true });
    await expect(editPrice).toBeVisible();
    await expect(page.getByRole("button", { name: "Try update again…", exact: true })).toBeVisible();
    const price = page.getByRole("spinbutton", { name: /item price/i });
    await expect(price).toBeVisible({ timeout: 20_000 });
    await page.screenshot({ path: info.outputPath("depop-actionable-error.png") });
    await editPrice.click();
    await expect(price).toBeFocused({ timeout: 15_000 });
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

test("repeated eBay UPC error parameters appear once in the eBay panel", async ({ page, phone, request }, info) => {
  const title = `eBay UPC single error ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  const rawEbayError = '25002: A user error has occurred. UPC has an invalid value of "76705295115". Enter a valid value and try again, or you can leave the UPC field blank. (0=UPC has an invalid value of 76705295115. Enter a valid value and try again, or you can leave the UPC field blank.; 1=UPC has an invalid value of 76705295115. Enter a valid value and try again, or you can leave the UPC field blank.; 2=UPC)';
  const expectedSaid = 'eBay said: UPC has an invalid value of "76705295115". Enter a valid value and try again, or you can leave the UPC field blank.';
  try {
    const saved = await request.put(`/api/conversations/${id}/listing`, { data: { expected_revision_id: "", listing: {
      title, description: "Holiday pajama top", price: 7.2, quantity: 1,
    } } });
    expect(saved.ok(), await saved.text()).toBe(true);
    await page.route(`**/api/conversations/${id}/native-marketplaces`, route => route.fulfill({ json: {
      ebay: {
        state: "not_saved", running: false, error_code: "rejected",
        error: "eBay did not accept some of this listing's details.",
        marketplace_message: rawEbayError,
      },
    } }));
    await openListing(page, phone, title);
    if (phone) await page.getByRole("tab", { name: "Listing", exact: true }).click();
    await openForm(page, phone, "eBay");
    await expect(page.getByText("eBay did not accept some of this listing's details.", { exact: true })).toBeVisible();
    await expect(page.getByText(expectedSaid, { exact: true })).toBeVisible();
    await expect(page.getByText(/1=UPC|2=UPC/)).toHaveCount(0);
    await page.screenshot({ path: info.outputPath("ebay-single-error.png") });
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

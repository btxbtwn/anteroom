import { createListing, expect, openListing, test } from "./fixtures";

test("General accepts the full waist and inseam printed on a jeans tag", async ({ page, phone, request }, info) => {
  const title = `Tagged men's jeans ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  try {
    const saved = await request.put(`/api/conversations/${id}/listing`, { data: { expected_revision_id: "", listing: {
      title, department: "Men", size: "32", price: 25,
      description: "Men's straight-leg jeans",
      category_path: "Clothing, Shoes & Accessories > Men > Men's Clothing > Jeans",
    } } });
    expect(saved.ok()).toBe(true);
    await openListing(page, phone, title);
    const size = page.locator('[data-listing-field="size"]');
    await size.fill("32 x 32");
    await page.getByRole("option", { name: "Use “32 x 32”", exact: true }).click();
    const readListing = async () => {
      const response = await request.get(`/api/conversations/${id}/listing`);
      return (await response.json()).listing;
    };
    await expect.poll(readListing).toMatchObject({
      size: "32 x 32",
      ebay_specifics: { size: "32", inseam: "32" },
      mercari_specifics: { size: "32" },
    });
    await page.reload();
    await openListing(page, phone, (await readListing()).title);
    await expect(size).toHaveValue("32 x 32");
    await expect(page.getByText("Loading categories...", { exact: true })).toHaveCount(0);
    await size.scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath("tagged-jeans-size.png") });
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

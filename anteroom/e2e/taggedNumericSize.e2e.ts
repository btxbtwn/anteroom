import { createListing, expect, openListing, test } from "./fixtures";

test("a tagged women's jeans size survives saving and reloading General", async ({ page, phone, request }, info) => {
  const title = `Tagged Jeans ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  try {
    const saved = await request.put(`/api/conversations/${id}/listing`, { data: { expected_revision_id: "", listing: {
      title, description: "Women's jeans with a size 12 tag", price: 25,
      category_path: "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
      direct_category_ids: { ebay: "11554" },
    } } });
    expect(saved.ok()).toBe(true);
    await openListing(page, phone, title);
    const size = page.locator('[data-listing-field="size"]');
    await size.fill("12");
    await page.getByRole("option", { name: "12", exact: true }).click({ timeout: 5000 });
    await expect.poll(async () => {
      const response = await request.get(`/api/conversations/${id}/listing`);
      return (await response.json()).listing.size;
    }).toBe("12");
    await page.reload();
    await openListing(page, phone, title);
    await expect(size).toHaveValue("12");
    const validation = await request.post(`/api/conversations/${id}/listing/validate`);
    expect(validation.ok()).toBe(true);
    expect((await validation.json()).errors).not.toContainEqual(
      expect.objectContaining({ message: "eBay size must match the general size" }),
    );
    await page.screenshot({ path: info.outputPath("tagged-size-12.png") });
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

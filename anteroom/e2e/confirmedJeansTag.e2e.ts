import { createListing, expect, openListing, test } from "./fixtures";

test("a confirmed women's jeans tag rejects letter sizes and survives saving General", async ({ page, phone, request }, info) => {
  const title = `Confirmed Jeans 12M ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  try {
    const saved = await request.put(`/api/conversations/${id}/listing`, { data: { expected_revision_id: "", listing: {
      title, description: "Women's jeans with a size 12 tag", price: 25,
      category_path: "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
      direct_category_ids: { ebay: "11554" },
      size: "L", sizeType: "Regular",
      _generation_size: { value: "12", source: "tag" },
      ebay_specifics: { size: "12", sizeType: "Regular", waistSize: "30", inseam: "28" },
      depop_specifics: { size: "12" },
    } } });
    expect(saved.ok()).toBe(true);
    const validate = async () => {
      const response = await request.post(`/api/conversations/${id}/listing/validate`);
      expect(response.ok()).toBe(true);
      return (await response.json()).errors;
    };
    const mismatch = expect.objectContaining({
      field: "size",
      message: "General size must match the confirmed jeans tag size 12.",
    });
    expect(await validate()).toContainEqual(mismatch);

    await openListing(page, phone, title);
    const size = page.locator('[data-listing-field="size"]');
    await size.fill("12");
    await page.getByRole("option", { name: "12", exact: true }).click({ timeout: 5000 });
    await expect.poll(async () => {
      const response = await request.get(`/api/conversations/${id}/listing`);
      return (await response.json()).listing;
    }).toMatchObject({ size: "12", title, ebay_specifics: { waistSize: "30", inseam: "28" } });
    await page.reload();
    await openListing(page, phone, title);
    await expect(size).toHaveValue("12");
    expect((await validate()).filter((error: { field: string }) => error.field === "size")).toEqual([]);
    await page.screenshot({ path: info.outputPath("confirmed-jeans-tag-12.png") });
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

import { createListing, expect, openListing, test } from "./fixtures";
import { openForm } from "./marketplaceRail";

test("a marketplace description that differs from General can copy General in one click", async ({ page, request, phone }, info) => {
  test.setTimeout(150_000);
  const title = `Description sync ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  const general = "General description with measurements";
  try {
    const saved = await request.put(`/api/conversations/${id}/listing`, { data: {
      expected_revision_id: "",
      listing: {
        title,
        description: general,
        price: 25,
        poshmark_specifics: { description: "Poshmark's own copy" },
      },
    } });
    expect(saved.ok(), await saved.text()).toBe(true);
    await page.route("**/api/settings/marketplaces", async route => {
      const response = await route.fetch();
      await route.fulfill({ response, json: { ...await response.json(), selected: ["poshmark"] } });
    });
    await openListing(page, phone, title);
    await openForm(page, phone, "Poshmark");
    const form = page.getByRole("group", { name: "Poshmark listing fields" });
    const description = form.getByRole("textbox", { name: /description/i }).first();
    await expect(description).toHaveValue("Poshmark's own copy", { timeout: 30_000 });
    await expect(form.getByText("Differs from General description.")).toBeVisible();
    await form.getByRole("button", { name: "Copy General description into Description" }).click();
    await expect(description).toHaveValue(general);
    await expect(form.getByText("Differs from General description.")).toHaveCount(0);
    await expect.poll(async () => {
      const body = await (await request.get(`/api/conversations/${id}/listing`)).json();
      return body.listing.poshmark_specifics?.description ?? body.listing.description;
    }).toBe(general);
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

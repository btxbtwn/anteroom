import { expect, test } from "./fixtures";

test("comps during generation start off and are the seller's choice", async ({ page, request, phone }, info) => {
  const saved = await request.get("/api/settings/generation-comps");
  expect(await saved.json()).toMatchObject({ enabled: false, available: true });

  // The sandbox's settings are shared by every test: answer the save here instead of storing it.
  const writes: string[] = [];
  await page.route(/\/api\/settings\/generation-comps$/, async (route) => {
    if (route.request().method() !== "PUT") return route.fallback();
    writes.push(route.request().postData() ?? "");
    await route.fulfill({ json: { ok: true, enabled: true, available: true, unavailable_reason: null } });
  });
  await page.route(/\/api\/updates(?:\/progress)?$/, route => route.fulfill({ json: { available: false, status: "idle" } }));

  await page.goto("/");
  if (phone) await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: "Listings" }).click();
  const toggle = page.getByRole("switch", { name: "Sold and live comps during generation" });
  await toggle.evaluate((element) => element.closest("section")?.scrollIntoView({ block: "start" }));
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  await info.attach("generation-comps-off.png", { body: await page.screenshot({ scale: "css" }), contentType: "image/png" });

  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-checked", "true");
  expect(writes.map((body) => JSON.parse(body))).toEqual([{ enabled: true }]);
});

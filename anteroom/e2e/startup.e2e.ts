import { expect, test } from "./fixtures";

test("a failed startup download offers to reload the workspace", async ({ page }) => {
  // The dev server loads /src/main.tsx (after Vite's /@vite/client); the prebuilt bundle loads a hashed /assets/ module.
  const html = await (await page.request.get("/")).text();
  const srcs = [...html.matchAll(/<script\b[^>]*\btype="module"[^>]*\bsrc="([^"]+)"/g)].map(match => match[1]);
  const src = srcs.find(value => !new URL(value, "http://localhost").pathname.startsWith("/@"));
  expect(src, "the page has an entry module").toBeTruthy();
  const entryPath = new URL(src!, "http://localhost").pathname;
  const entryModule = (url: URL) => url.pathname === entryPath;
  await page.route(entryModule, route => route.fulfill({ status: 404 }));
  await page.goto("/");

  const startup = page.getByRole("main", { name: "Opening Anteroom" });
  await expect(startup.getByRole("alert")).toHaveText("Could not load Anteroom. Reload to try again.");
  await expect(startup.locator(".startup-spinner")).toBeHidden();
  await page.unroute(entryModule);
  await startup.getByRole("button", { name: "Reload Anteroom" }).click();
  await expect(startup).toHaveCount(0);
});

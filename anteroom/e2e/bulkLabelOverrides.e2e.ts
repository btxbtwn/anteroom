import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createListing, expect, openListing, test } from "./fixtures";

const samplePhoto = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAQAAAAGCAIAAABrW6giAAAAFElEQVR4nGM8ISfHAANMDEiAHA4AT/wBEFJ55UUAAAAASUVORK5CYII=",
  "base64",
);

test("bulk upload applies global labels and lets each item override or clear them", async ({ page, phone, request }, info) => {
  test.setTimeout(90_000);
  const title = `Bulk labels ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  const directory = await mkdtemp(join(tmpdir(), "bulk-labels-"));
  const created: string[] = [];
  try {
    for (const name of ["Coat", "Jeans", "Hat"]) {
      await mkdir(join(directory, name));
      await writeFile(join(directory, name, "front.png"), samplePhoto);
    }
    await openListing(page, phone, title);
    if (phone) await page.getByRole("tab", { name: "Listing" }).click();
    await page.locator("input[webkitdirectory]").setInputFiles(directory);

    const dialog = page.getByRole("dialog", { name: "Set details for 3 listings" });
    await expect(dialog).toBeVisible();

    const globalLabels = dialog.locator("#bulk-upload-labels");
    await globalLabels.click();
    await globalLabels.fill("Box 1, Spring,");

    const rowFor = (name: string) =>
      dialog.locator("li.bulk-upload-group").filter({ has: page.getByRole("textbox", { name: `Size for ${name}`, exact: true }) });

    const coatRow = rowFor("Coat");
    const jeansRow = rowFor("Jeans");
    const hatRow = rowFor("Hat");

    await expect(coatRow.getByRole("button", { name: "Remove Box 1 from this item" })).toBeVisible();
    await expect(jeansRow.getByRole("button", { name: "Remove Box 1 from this item" })).toBeVisible();
    await expect(hatRow.getByRole("button", { name: "Remove Box 1 from this item" })).toBeVisible();

    // Override Jeans: drop Box 1 and add Raghouse Lot.
    await jeansRow.getByRole("button", { name: "Remove Box 1 from this item" }).click();
    const jeansLabels = jeansRow.getByRole("combobox", { name: "Labels for Jeans" });
    await jeansLabels.fill("Raghouse Lot,");
    await expect(jeansRow.getByRole("button", { name: "Use global labels for Jeans" })).toBeVisible();

    // Clear Hat: drop both global labels so it saves with no labels.
    await hatRow.getByRole("button", { name: "Remove Box 1 from this item" }).click();
    await hatRow.getByRole("button", { name: "Remove Spring from this item" }).click();
    await expect(hatRow.getByRole("button", { name: "Use global labels for Hat" })).toBeVisible();
    // Dismiss any open label suggestions dropdown before capturing the screenshot.
    await page.keyboard.press("Escape");

    await page.screenshot({ path: info.outputPath("bulk-label-overrides.png") });

    page.on("response", async (response) => {
      if (response.request().method() === "POST" && response.url().endsWith("/api/conversations") && response.ok()) {
        created.push((await response.json()).id);
      }
    });

    await dialog.getByRole("button", { name: "Create drafts only" }).click();
    await expect(dialog).toBeHidden();
    await expect.poll(() => created.length, { timeout: 30_000 }).toBe(3);

    const savedLabels = async () => Object.fromEntries(await Promise.all(created.map(async (draftID) => {
      const draft = await (await request.get(`/api/conversations/${draftID}`)).json();
      return [draft.title, draft.vendoo_labels ?? []];
    })));
    await expect.poll(savedLabels, { timeout: 30_000 }).toEqual({
      Coat: ["Box 1", "Spring"],
      Jeans: ["Spring", "Raghouse Lot"],
      Hat: [],
    });
  } finally {
    for (const draftID of [id, ...created]) await request.delete(`/api/conversations/${draftID}`);
    await rm(directory, { recursive: true, force: true });
  }
});

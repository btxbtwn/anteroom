import { expect, test } from "./fixtures";

const previewUrl = "/?welcome=sunrise";
const greeting = "What should we start with today?";

test("the sunrise welcome is an opt-in page with keyboard navigation", async ({ page, phone, browserName }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Today", exact: true })).toBeAttached();
  await expect(page.getByRole("heading", { name: greeting })).toHaveCount(0);

  await page.goto(previewUrl, { waitUntil: "commit" });
  await expect(page.getByRole("heading", { name: greeting })).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  const shortcuts = page.getByRole("group", { name: "Workspace shortcuts" });
  await expect(shortcuts.getByRole("button")).toHaveText(["Inventory", "Create draft", "Analytics", "Settings"]);
  await expect(shortcuts.getByRole("button", { name: "Inventory" })).toHaveCSS("cursor", phone ? "pointer" : /ant-cursor/);
  const continueButton = page.getByRole("button", { name: "Continue to Today" });
  // WebKit uses Option+Tab to move through every control with its default keyboard settings.
  await page.keyboard.press(browserName === "webkit" ? "Alt+Tab" : "Tab");
  await expect(continueButton).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Today", exact: true })).toBeAttached();
  await expect(page.getByRole("heading", { name: greeting })).toHaveCount(0);
});

for (const action of ["Inventory", "Create draft", "Analytics", "Settings"] as const) {
  test(`the sunrise welcome opens ${action}`, async ({ page, phone }) => {
    await page.goto(previewUrl, { waitUntil: "commit" });
    const shortcuts = page.getByRole("group", { name: "Workspace shortcuts" });
    const shortcut = shortcuts.getByRole("button", { name: action, exact: true });
    if (phone) await shortcut.tap();
    else await shortcut.click();
    await expect(shortcuts).toHaveCount(0);

    if (action === "Inventory") {
      await expect(page.getByRole("tablist", { name: "Inventory views" })).toBeVisible();
    } else if (action === "Analytics") {
      await expect(page.getByRole("tab", { name: "Inventory analytics", exact: true })).toBeVisible();
    } else if (action === "Settings") {
      await expect(page.getByRole("button", { name: "General", exact: true })).toBeVisible();
    } else {
      await expect(page).toHaveURL(/[?&]listing=[^&]+/);
    }
  });
}

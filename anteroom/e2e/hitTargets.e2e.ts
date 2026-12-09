import type { Page } from "@playwright/test";
import { createListing, expect, openListing, test } from "./fixtures";

async function openInventory(page: Page, phone: boolean) {
  await page.goto("/");
  if (phone) {
    await page.getByRole("button", { name: "Open navigation" }).click();
    await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Inventory" }).click();
    await expect(page.getByRole("navigation", { name: "Pages" })).toBeHidden();
  }
  await expect(page.getByRole("list", { name: "Listings" }).getByRole("link").first()).toBeVisible();
}

async function openGeneralSettings(page: Page, phone: boolean) {
  await page.goto("/");
  if (phone) await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: "General", exact: true }).click();
  if (phone) {
    const close = page.getByRole("button", { name: "Close navigation" });
    if (await close.isVisible()) await close.click();
  }
  await expect(page.getByRole("button", { name: "View changelog" })).toBeVisible();
}

async function checkVisibleButtonHitTargets(page: Page, rootSelector = "body") {
  await page.waitForFunction((selector) => {
    const settledAnimations = document.getAnimations()
      .every(animation => animation.playState !== "running" || animation.effect?.getTiming().iterations === Infinity);
    if (!settledAnimations) return false;
    if (selector === "body") return true;
    const root = document.querySelector(selector);
    if (!root) return false;
    const rect = root.getBoundingClientRect();
    // On WebKit, drawer slide-in transitions can settle a frame after getAnimations() clears.
    return rect.width > 0 && rect.left >= -1 && rect.right <= window.innerWidth + 1;
  }, rootSelector);
  return page.evaluate((selector) => {
    const root = document.querySelector(selector);
    if (!root) {
      return { checked: 0, issues: [{ label: selector, issue: "root container not found", rect: { left: 0, top: 0, width: 0, height: 0 } }] };
    }
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const buttons = Array.from(root.querySelectorAll<HTMLButtonElement>("button"));
    const issues: Array<{ label: string; issue: string; rect: { left: number; top: number; width: number; height: number } }> = [];
    let checked = 0;
    for (const btn of buttons) {
      if (btn.disabled || btn.getAttribute("aria-hidden") === "true") continue;
      if (btn.closest("[aria-hidden='true'], [inert]")) continue;
      const style = getComputedStyle(btn);
      if (style.display === "none" || style.visibility === "hidden" || style.pointerEvents === "none" || parseFloat(style.opacity) === 0) {
        continue;
      }
      const rect = btn.getBoundingClientRect();
      if (rect.width < 4 || rect.height < 4) continue;
      // Only audit buttons currently inside the viewport vertically and horizontally.
      if (rect.bottom <= 0 || rect.top >= vh || rect.right <= 0 || rect.left >= vw) continue;
      // Skip buttons partially scrolled inside a horizontally scrollable container (e.g. tab strips).
      let clippedByScroller = false;
      for (let parent = btn.parentElement; parent; parent = parent.parentElement) {
        const ps = getComputedStyle(parent);
        if (ps.overflowX === "auto" || ps.overflowX === "scroll" || ps.overflowY === "auto" || ps.overflowY === "scroll") {
          const pr = parent.getBoundingClientRect();
          if (rect.left < pr.left - 1 || rect.right > pr.right + 1 || rect.top < pr.top - 1 || rect.bottom > pr.bottom + 1) {
            clippedByScroller = true;
            break;
          }
        }
      }
      if (clippedByScroller) continue;
      checked += 1;
      const label = (btn.getAttribute("aria-label") || btn.textContent || "").trim().slice(0, 60) || btn.className.slice(0, 40);
      const box = {
        left: Math.round(rect.left),
        top: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height),
      };
      // Viewport horizontal clipping check (allow 1px subpixel rounding).
      if (rect.left < -1 || rect.right > vw + 1) {
        issues.push({ label, issue: `clipped horizontally outside [0, ${vw}]`, rect: box });
        continue;
      }
      // Center hit-target overlap check: another interactive element or overlay must not steal the center tap.
      const cx = Math.min(vw - 1, Math.max(1, rect.left + rect.width / 2));
      const cy = Math.min(vh - 1, Math.max(1, rect.top + rect.height / 2));
      const hit = document.elementFromPoint(cx, cy);
      if (!hit || (!btn.contains(hit) && !hit.contains(btn))) {
        const blocker = hit ? `${hit.tagName.toLowerCase()}${hit.id ? `#${hit.id}` : ""}` : "null";
        issues.push({ label, issue: `center (${Math.round(cx)}, ${Math.round(cy)}) hit ${blocker} instead of button`, rect: box });
      }
    }
    return { checked, issues };
  }, rootSelector);
}

test("visible interactive buttons on mobile have unoccluded elementFromPoint hit targets within viewport", async ({ page, phone, request }, info) => {
  test.skip(!phone, "Mobile touch-target hit verification applies to phone viewports.");

  await openInventory(page, phone);
  // On phone, Inventory opens as a full-screen aside overlay above <main>, so audit the active overlay surface.
  const inventoryAudit = await checkVisibleButtonHitTargets(page, "aside#listings-sidebar");
  expect(inventoryAudit.checked).toBeGreaterThan(0);
  expect(inventoryAudit.issues).toEqual([]);

  await openGeneralSettings(page, phone);
  const settingsAudit = await checkVisibleButtonHitTargets(page);
  expect(settingsAudit.checked).toBeGreaterThan(0);
  expect(settingsAudit.issues).toEqual([]);

  const title = `HitTargets ${info.project.name} ${Date.now()}`;
  const id = await createListing(request, title);
  try {
    await openListing(page, phone, title);
    await expect(page.getByRole("button", { name: "Generate listing", exact: true })).toBeVisible();
    const listingAudit = await checkVisibleButtonHitTargets(page);
    expect(listingAudit.checked).toBeGreaterThan(0);
    expect(listingAudit.issues).toEqual([]);
  } finally {
    await request.delete(`/api/conversations/${id}`);
  }
});

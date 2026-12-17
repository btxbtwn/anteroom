import type { Page } from "@playwright/test";
import { openForm as legacyOpenForm } from "./fixtures";

/** Open a listing's marketplace form from the desktop rail or the phone picker. */
export async function openForm(page: Page, phone: boolean, name: string): Promise<void> {
  const nav = page.getByRole("navigation", { name: "Marketplaces" });
  if (phone) {
    await legacyOpenForm(page, phone, name);
  } else {
    await nav.getByRole("listitem", { name, exact: true }).getByRole("button").first().click();
  }
}

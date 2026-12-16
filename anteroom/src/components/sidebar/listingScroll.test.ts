// @vitest-environment happy-dom
import { beforeEach, describe, expect, it } from "vitest";
import { inventoryViewStorageKey } from "../../lib/inventoryViewStorage";
import {
  flushListingScroll,
  getListingScroll,
  reloadListingScrollForTest,
  resetListingScrollForTest,
  setListingScroll,
} from "./listingScroll";

beforeEach(() => {
  sessionStorage.clear();
  resetListingScrollForTest();
});

describe("listing sidebar scroll memory", () => {
  it("remembers desktop and phone scroll positions across a reload", () => {
    setListingScroll("desktop", 240);
    setListingScroll("mobile", 180);
    flushListingScroll();
    reloadListingScrollForTest();
    expect(getListingScroll("desktop")).toBe(240);
    expect(getListingScroll("mobile")).toBe(180);
  });

  it("falls back to the top for corrupt saved values", () => {
    sessionStorage.setItem(inventoryViewStorageKey("anteroom.listingScroll.v1")!, JSON.stringify({ desktop: "far", mobile: -10 }));
    reloadListingScrollForTest();
    expect(getListingScroll("desktop")).toBe(0);
    expect(getListingScroll("mobile")).toBe(0);
  });
});

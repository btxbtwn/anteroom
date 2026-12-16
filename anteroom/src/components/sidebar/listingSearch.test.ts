// @vitest-environment happy-dom
import { beforeEach, describe, expect, it } from "vitest";
import { inventoryViewStorageKey } from "../../lib/inventoryViewStorage";
import { getListingSearch, reloadListingSearchForTest, setListingSearch } from "./listingSearch";

beforeEach(() => {
  sessionStorage.clear();
  setListingSearch("");
});

describe("listing search", () => {
  it("remembers the search text across a reload and clears it when emptied", () => {
    setListingSearch("rain jacket");
    reloadListingSearchForTest();
    expect(getListingSearch()).toBe("rain jacket");

    setListingSearch("");
    expect(sessionStorage.getItem(inventoryViewStorageKey("anteroom.listingSearch.v1")!)).toBeNull();
    reloadListingSearchForTest();
    expect(getListingSearch()).toBe("");
  });

  it("keeps working when storage is blocked", () => {
    const original = Storage.prototype.getItem;
    Storage.prototype.getItem = () => { throw new Error("blocked"); };
    try {
      reloadListingSearchForTest();
      expect(getListingSearch()).toBe("");
    } finally {
      Storage.prototype.getItem = original;
    }
  });
});

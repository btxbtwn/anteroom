import { describe, expect, it, vi } from "vitest";
import {
  DEFAULT_LISTING_FILTERS,
  LISTING_STATUS_TABS,
  compactCount,
  emptyTabLabel,
  activeFilterChips,
  activeFilterCount,
  filterListings,
  labelOptions,
  labelFacets,
  listingStatusTab,
  listingTab,
  marketplaceOptions,
  marketplaceOptionSets,
  matchesSearch,
  noMatchingListingsMessage,
  removeActiveFilter,
  sortListings,
  statusForSort,
  statusCounts,
  visibleInInventory,
  isStale,
  labelCounts,
  listedDaysAgo,
  marketplaceCounts,
  notListedCount,
  notListedOnCounts,
  needsAction,
  needsActionCount,
  failedMarketplaces,
  toggleMarketplaceFilter,
  toggleNotListedAnywhere,
  toggleNotListedMarketplaceFilter,
  staleCounts,
  unsentCount,
  missingSaleCount,
  toggleValue,
  type FilterableListing,
} from "./inventoryFilters";

const tee: FilterableListing = {
  title: "Nike Tee Black M",
  status: "active",
  sku: "NIKE-TEE-M",
  price: 24,
  created_at: "2026-09-01T00:00:00Z",
  updated_at: "2026-09-18T00:00:00Z",
  vendoo_labels: ["A19", "To List"],
  vendoo_marketplaces: ["ebay", "poshmark"],
  oldest_listed_at: "2026-06-20T00:00:00Z",
};
const boots: FilterableListing = {
  title: "Doc Martens 1460",
  status: "sold",
  sku: "DOC-1460-9",
  price: 120,
  created_at: "2026-08-01T00:00:00Z",
  updated_at: "2026-09-19T00:00:00Z",
  vendoo_labels: ["Vintage"],
  vendoo_marketplaces: ["depop"],
  oldest_listed_at: "2026-01-05T00:00:00Z",
};
const draft: FilterableListing = {
  title: "Untitled",
  status: "draft",
  created_at: "2026-09-10T00:00:00Z",
  updated_at: "2026-09-10T00:00:00Z",
  vendoo_labels: [],
  vendoo_marketplaces: [],
};
const inProgress: FilterableListing = {
  ...draft,
  title: "Generating listing",
  status: "in_progress",
};
const inventory = [tee, boots, draft];

const withFilters = (overrides: Partial<typeof DEFAULT_LISTING_FILTERS>) => ({
  ...DEFAULT_LISTING_FILTERS,
  ...overrides,
});

describe("matchesSearch", () => {
  it("matches title and SKU, case-insensitively", () => {
    expect(matchesSearch(tee, "nike tee")).toBe(true);
    expect(matchesSearch(tee, "nike-tee-m")).toBe(true);
    expect(matchesSearch(tee, "martens")).toBe(false);
  });

  it("matches the labels a listing wears", () => {
    expect(matchesSearch(tee, "a19")).toBe(true);
    expect(matchesSearch(boots, "a19")).toBe(false);
  });

  it("keeps everything for an empty query", () => {
    expect(matchesSearch(draft, "")).toBe(true);
  });
});

describe("filterListings", () => {
  it("opens on Active", () => {
    expect(DEFAULT_LISTING_FILTERS.status).toBe("active");
    expect(filterListings(inventory, "", DEFAULT_LISTING_FILTERS)).toEqual([tee]);
  });

  it("searches within the tab in front of the seller", () => {
    expect(filterListings(inventory, "martens", DEFAULT_LISTING_FILTERS)).toEqual([]);
    expect(filterListings(inventory, "martens", withFilters({ status: "sold" }))).toEqual([boots]);
  });

  it("filters by status tab", () => {
    expect(filterListings(inventory, "", withFilters({ status: "sold" }))).toEqual([boots]);
  });

  it("keeps a live item under Active while a job runs on it, and unlisted sends under Draft", () => {
    const liveSending = { ...tee, id: "live-sending", status: "listing", direct_marketplaces: ["poshmark"], vendoo_marketplaces: [] };
    const importedSending = { ...tee, id: "imported-sending", status: "listing", vendoo_marketplaces: ["poshmark"], direct_marketplaces: [] };
    const draftSending = { ...draft, id: "draft-sending", status: "listing", direct_marketplaces: [], vendoo_marketplaces: [] };
    const delistedSending = {
      ...draft,
      id: "delisted-sending",
      status: "listing",
      vendoo_marketplaces: ["poshmark", "sellwild"],
      removed_marketplaces: ["poshmark"],
    };

    expect(listingTab(liveSending)).toBe("active");
    expect(listingTab(importedSending)).toBe("active");
    expect(listingTab(draftSending)).toBe("draft");
    expect(listingTab(delistedSending)).toBe("draft");

    const rows = [liveSending, draftSending];
    expect(filterListings(rows, "", withFilters({ status: "active" })).map((row) => row.id)).toEqual(["live-sending"]);
    expect(filterListings(rows, "", withFilters({ status: "draft" })).map((row) => row.id)).toEqual(["draft-sending"]);
    expect(statusCounts(rows)).toEqual({ active: 1, draft: 1 });
  });

  it("keeps an in-progress listing in the Draft tab", () => {
    expect(listingStatusTab("in_progress")).toBe("draft");
    expect(listingStatusTab("inactive")).toBe("draft");
    // A send in progress, or a status this build does not know, still has a tab.
    expect(listingStatusTab("listing")).toBe("draft");
    expect(listingStatusTab("archived")).toBe("draft");
    // A failed send never went live, so it is a draft too; its row keeps the Failed label.
    expect(listingStatusTab("failed")).toBe("draft");
    expect(filterListings([...inventory, inProgress], "", withFilters({ status: "draft" }))).toEqual([
      draft,
      inProgress,
    ]);
  });

  it("matches any selected marketplace", () => {
    expect(filterListings(inventory, "", withFilters({ marketplaces: ["depop", "ebay"] }))).toEqual([tee]);
    expect(filterListings(inventory, "", withFilters({ status: "sold", marketplaces: ["depop", "ebay"] }))).toEqual([boots]);
    expect(filterListings(inventory, "", withFilters({ marketplaces: ["etsy"] }))).toEqual([]);
  });

  it("matches any selected label, ignoring case", () => {
    expect(filterListings(inventory, "", withFilters({ labels: ["to list"] }))).toEqual([tee]);
  });

  it("shows only unlisted items when Not listed anywhere is on", () => {
    expect(filterListings(inventory, "", withFilters({ status: "draft", notListed: true }))).toEqual([draft]);
  });

  it("shows only items missing from ALL selected Not listed on marketplaces at once", () => {
    const onEbayPosh = { ...tee, id: "ebay-posh", vendoo_marketplaces: ["ebay", "poshmark"] };
    const onEbayPoshMercari = { ...tee, id: "ebay-posh-mercari", vendoo_marketplaces: ["ebay", "poshmark", "mercari"] };
    const onEbayPoshDepop = { ...tee, id: "ebay-posh-depop", vendoo_marketplaces: ["ebay", "poshmark", "depop"] };
    const onAllFour = { ...tee, id: "all-four", vendoo_marketplaces: ["ebay", "poshmark", "mercari", "depop"] };
    const crossList = [onEbayPosh, onEbayPoshMercari, onEbayPoshDepop, onAllFour];

    expect(
      filterListings(crossList, "", withFilters({ notListedMarketplaces: ["mercari", "depop"] })),
    ).toEqual([onEbayPosh]);
    expect(
      filterListings(crossList, "", withFilters({ marketplaces: ["ebay", "poshmark"], notListedMarketplaces: ["mercari", "depop"] })),
    ).toEqual([onEbayPosh]);
    expect(
      filterListings(inventory, "", withFilters({ status: "draft", notListedMarketplaces: ["ebay", "poshmark"] })),
    ).toEqual([draft]);
    expect(
      filterListings(inventory, "", withFilters({ status: "sold", notListedMarketplaces: ["ebay"] })),
    ).toEqual([boots]);
  });

  it("keeps Listed on, Not listed on and Not listed anywhere from contradicting each other", () => {
    let f = toggleNotListedMarketplaceFilter(DEFAULT_LISTING_FILTERS, "mercari");
    f = toggleNotListedMarketplaceFilter(f, "depop");
    expect(f.notListedMarketplaces).toEqual(["mercari", "depop"]);
    // Picking eBay under Listed on keeps Mercari & Depop under Not listed on.
    f = toggleMarketplaceFilter(f, "ebay");
    expect(f.marketplaces).toEqual(["ebay"]);
    expect(f.notListedMarketplaces).toEqual(["mercari", "depop"]);
    // Picking Mercari under Listed on removes it from Not listed on.
    f = toggleMarketplaceFilter(f, "mercari");
    expect(f.marketplaces).toEqual(["ebay", "mercari"]);
    expect(f.notListedMarketplaces).toEqual(["depop"]);
    // Turning on Not listed anywhere clears specific marketplace picks.
    f = toggleNotListedAnywhere(f);
    expect(f.notListed).toBe(true);
    expect(f.marketplaces).toEqual([]);
    expect(f.notListedMarketplaces).toEqual([]);
    // Picking a specific Not listed on marketplace turns off Anywhere.
    f = toggleNotListedMarketplaceFilter(f, "depop");
    expect(f.notListed).toBe(false);
    expect(f.notListedMarketplaces).toEqual(["depop"]);
  });

  it("keeps the other filters working alongside Not listed on", () => {
    expect(
      filterListings(inventory, "", withFilters({ notListedMarketplaces: ["depop"], labels: ["A19"] })),
    ).toEqual([tee]);
    expect(filterListings(inventory, "", withFilters({ notListed: true, labels: ["A19"] }))).toEqual([]);
  });

  it("filters and counts listings that failed to list on a marketplace (Needs action)", () => {
    const healthy: FilterableListing = {
      ...tee,
      id: "healthy",
      direct_records: { ebay: { state: "published", failed: false } },
    };
    const mercariFailed: FilterableListing = {
      ...tee,
      id: "mercari-failed",
      direct_records: {
        ebay: { state: "published", failed: false },
        mercari: { state: "not_saved", failed: true },
      },
    };
    const depopUnknown: FilterableListing = {
      ...tee,
      id: "depop-unknown",
      direct_records: { depop: { state: "unknown", failed: false } },
    };
    const failedDraft: FilterableListing = { ...draft, id: "failed-draft", status: "failed" };

    expect(needsAction(healthy)).toBe(false);
    expect(needsAction(mercariFailed)).toBe(true);
    expect(needsAction(depopUnknown)).toBe(true);
    expect(needsAction(failedDraft)).toBe(true);
    expect(failedMarketplaces(mercariFailed)).toEqual(["mercari"]);
    expect(failedMarketplaces(depopUnknown)).toEqual(["depop"]);
    expect(needsActionCount([healthy, mercariFailed, depopUnknown])).toBe(2);
    expect(
      filterListings([healthy, mercariFailed, depopUnknown], "", withFilters({ needsAction: true })),
    ).toEqual([mercariFailed, depopUnknown]);
    expect(activeFilterCount(withFilters({ needsAction: true }))).toBe(1);
  });

  it("combines search with the filters", () => {
    expect(filterListings(inventory, "doc", withFilters({ status: "sold" }))).toEqual([boots]);
    expect(filterListings(inventory, "doc", withFilters({ status: "active" }))).toEqual([]);
  });
});

describe("staleness", () => {
  const now = Date.parse("2026-09-20T00:00:00Z");

  it("measures the days since a listing went live", () => {
    expect(listedDaysAgo(tee, now)).toBe(92);
    expect(listedDaysAgo(draft, now)).toBeNull();
  });

  it("counts a listing stale once it has sat unsold past the cutoff", () => {
    expect(isStale(tee, 90, now)).toBe(true);
    expect(isStale(tee, 120, now)).toBe(false);
    // Sold is a finished story, and a draft never went live, so neither is stale.
    expect(isStale(boots, 30, now)).toBe(false);
    expect(isStale(draft, 30, now)).toBe(false);
    // No cutoff keeps everything, including the listings without a date.
    expect(isStale(draft, 0, now)).toBe(true);
  });

  it("filters and sorts by the listing date", () => {
    expect(filterListings(inventory, "", withFilters({ staleDays: 90 }), now)).toEqual([tee]);
    expect(filterListings(inventory, "", withFilters({ staleDays: 365 }), now)).toEqual([]);
    const fresh = { ...tee, title: "Fresh", oldest_listed_at: "2026-09-18T00:00:00Z" };
    // The draft has no listing date, so it sorts last whichever end is asked for.
    expect(sortListings([draft, tee, fresh], "stalest").map((l) => l.title)).toEqual([
      "Nike Tee Black M",
      "Fresh",
      "Untitled",
    ]);
    expect(sortListings([draft, tee, fresh], "freshest").map((l) => l.title)).toEqual([
      "Fresh",
      "Nike Tee Black M",
      "Untitled",
    ]);
  });

  it("counts the staleness cutoff as a filter", () => {
    expect(activeFilterCount(withFilters({ staleDays: 60 }))).toBe(1);
  });
});

describe("sortListings", () => {
  it("leaves the order alone for recent activity", () => {
    expect(sortListings(inventory, "recent")).toEqual(inventory);
  });

  it("sorts by date created and modified in both directions", () => {
    expect(sortListings(inventory, "created_desc")).toEqual([draft, tee, boots]);
    expect(sortListings(inventory, "created_asc")).toEqual([boots, tee, draft]);
    expect(sortListings(inventory, "modified_desc")).toEqual([boots, tee, draft]);
    expect(sortListings(inventory, "modified_asc")).toEqual([draft, tee, boots]);
  });

  it("sorts alphabetically and by price", () => {
    expect(sortListings(inventory, "title_asc")).toEqual([boots, tee, draft]);
    expect(sortListings(inventory, "title_desc")).toEqual([draft, tee, boots]);
    expect(sortListings(inventory, "price_desc")).toEqual([boots, tee, draft]);
    expect(sortListings(inventory, "price_asc")).toEqual([tee, boots, draft]);
  });

  it("sorts by the latest sale on the ledger, the date Analytics shows", () => {
    const olderSale: FilterableListing = { title: "Older sale", sold_at: "2026-10-20T18:30:28+00:00" };
    const ebaySale: FilterableListing = { title: "eBay sale", sold_at: "2026-11-02T03:51:17+00:00" };
    const unsold: FilterableListing = { title: "Unsold" };
    expect(sortListings([unsold, olderSale, ebaySale], "sold_desc").map((l) => l.title)).toEqual(["eBay sale", "Older sale", "Unsold"]);
  });

  it("sorts by SKU and leaves listings without one at the end", () => {
    expect(sortListings(inventory, "sku_asc")).toEqual([boots, tee, draft]);
    expect(sortListings(inventory, "sku_desc")).toEqual([tee, boots, draft]);
  });
});

describe("filter options", () => {
  const finishedDraft = { ...draft, id: "finished-draft", settled_at: "2026-10-28T12:00:00Z" };

  it("counts only the draft rows the working list shows", () => {
    const listings = [draft, finishedDraft];
    const shown = filterListings(listings, "", withFilters({ status: "draft" }))
      .filter((listing) => visibleInInventory(listing, "draft"));
    expect(shown).toEqual([draft]);
    expect(statusCounts(listings)).toEqual({ draft: shown.length });
  });

  it("includes finished drafts in search and when the finished draft is open", () => {
    const listings = [draft, finishedDraft];
    expect(visibleInInventory(finishedDraft, "draft", true)).toBe(true);
    expect(statusCounts(listings, true)).toEqual({ draft: 2 });
    expect(visibleInInventory(finishedDraft, "draft", false, finishedDraft.id)).toBe(true);
    expect(statusCounts(listings, false, finishedDraft.id)).toEqual({ draft: 2 });
    expect(statusCounts(listings, false, "another-listing")).toEqual({ draft: 1 });
  });

  it("keeps finished sold listings in the Sold count", () => {
    const sold = { ...boots, settled_at: "2026-10-28T12:00:00Z" };
    expect(visibleInInventory(sold, "sold")).toBe(true);
    expect(statusCounts([draft, sold])).toEqual({ draft: 1, sold: 1 });
  });

  it("counts each status tab", () => {
    expect(statusCounts(inventory)).toEqual({ active: 1, sold: 1, draft: 1 });
  });

  it("counts an in-progress listing as a draft", () => {
    expect(statusCounts([...inventory, inProgress])).toEqual({ active: 1, sold: 1, draft: 2 });
  });

  it("counts a Vendoo draft Anteroom published as listed", () => {
    const jacket: FilterableListing = {
      ...draft,
      title: "Columbia XL",
      direct_marketplaces: ["depop", "ebay"],
      unsent_edits: true,
    };
    expect(statusCounts([jacket])).toEqual({ active: 1 });
    expect(filterListings([jacket], "", withFilters({ status: "active", marketplaces: ["depop"] }))).toEqual([jacket]);
    expect(filterListings([jacket], "", withFilters({ notListed: true }))).toEqual([]);
    expect(marketplaceCounts([jacket])).toMatchObject({ depop: 1, ebay: 1 });
    const formerlyFailed = { ...jacket, status: "failed" };
    expect(filterListings([formerlyFailed], "", withFilters({ status: "active" }))).toEqual([formerlyFailed]);
    expect(filterListings([formerlyFailed], "", withFilters({ status: "draft" }))).toEqual([]);
  });

  it("lists every label once, sorted", () => {
    expect(labelOptions([tee, boots, { vendoo_labels: ["a19"] }])).toEqual(["A19", "To List", "Vintage"]);
  });

  it("keeps Settings' marketplace order and appends the rest", () => {
    expect(marketplaceOptions(inventory, ["poshmark", "ebay", "mercari"])).toEqual(["poshmark", "ebay", "depop"]);
    // Asking what is missing from a marketplace needs the ones nothing sits on yet.
    expect(marketplaceOptions(inventory, ["poshmark", "ebay", "mercari"], true)).toEqual([
      "poshmark",
      "ebay",
      "mercari",
      "depop",
    ]);
  });

  it("does not offer Sellwild in the marketplace filter", () => {
    const withSellwild = [
      ...inventory,
      { ...tee, id: "wild", vendoo_marketplaces: ["ebay", "sellwild"] },
    ];
    expect(marketplaceOptions(withSellwild, ["ebay", "poshmark"])).toEqual(["ebay", "poshmark", "depop"]);
    expect(marketplaceOptions(withSellwild, ["ebay", "poshmark"])).not.toContain("sellwild");
  });

  it("counts what is filtering the list", () => {
    expect(activeFilterCount(DEFAULT_LISTING_FILTERS)).toBe(0);
    // The selected tab is already visible; it is not a menu filter.
    expect(activeFilterCount(withFilters({ status: "sold" }))).toBe(0);
    expect(activeFilterCount(withFilters({ status: "sold", labels: ["A19"], notListed: true }))).toBe(2);
    expect(activeFilterCount(withFilters({ notListedMarketplaces: ["ebay"] }))).toBe(1);
    expect(activeFilterCount(withFilters({ notListedMarketplaces: ["mercari", "depop"] }))).toBe(2);
    expect(activeFilterCount(withFilters({ marketplaces: ["ebay"], notListedMarketplaces: ["mercari", "depop"] }))).toBe(3);
  });

  it("counts what each marketplace and label row would keep", () => {
    expect(marketplaceCounts(inventory)).toEqual({ ebay: 1, poshmark: 1, depop: 1 });
    expect(labelCounts(inventory)).toEqual({ a19: 1, "to list": 1, vintage: 1 });
    // The draft carries no marketplaces, so it is already one of the unlisted.
    expect(notListedCount([...inventory, { title: "Nothing yet" }])).toBe(2);
    expect(notListedOnCounts(inventory, ["ebay", "depop"])).toEqual({ ebay: 2, depop: 2 });
  });

  it("counts what each staleness cutoff would keep", () => {
    // 2026-09-20: the tee went live 92 days back, the sold boots 258.
    const now = Date.parse("2026-09-20T00:00:00Z");
    expect(staleCounts(inventory, now)).toEqual({ 30: 1, 60: 1, 90: 1 });
    expect(Object.keys(staleCounts(inventory, now, 45))).toEqual(["30", "45", "60", "90"]);
    expect(staleCounts([{ ...tee, status: "active", oldest_listed_at: "2026-09-01T00:00:00Z" }], now)).toEqual({
      30: 0,
      60: 0,
      90: 0,
    });
  });

  it("shortens a count that would push the status tabs into each other", () => {
    expect(compactCount(0)).toBe("0");
    expect(compactCount(629)).toBe("629");
    expect(compactCount(999)).toBe("999");
    expect(compactCount(1121)).toBe("1.1k");
    expect(compactCount(2000)).toBe("2k");
    expect(compactCount(12345)).toBe("12.3k");
    expect(compactCount(120000)).toBe("120k");
  });

  it("toggles a value in and out", () => {
    expect(toggleValue(["ebay"], "etsy")).toEqual(["ebay", "etsy"]);
    expect(toggleValue(["ebay", "etsy"], "ebay")).toEqual(["etsy"]);
  });
});

describe("missing sale details", () => {
  const incomplete: FilterableListing = { ...tee, status: "sold", missing_sale_data: ["fees", "sale date"] };
  const complete: FilterableListing = { ...tee, status: "sold", missing_sale_data: [] };
  const unsold: FilterableListing = { ...tee };

  it("keeps only listings whose sale is missing details", () => {
    const rows = filterListings([incomplete, complete, unsold], "", { ...DEFAULT_LISTING_FILTERS, status: "sold", missingSale: true });
    expect(rows).toEqual([incomplete]);
  });

  it("counts them for the filter row and the Filters badge", () => {
    expect(missingSaleCount([incomplete, complete, unsold, incomplete])).toBe(2);
    expect(activeFilterCount({ ...DEFAULT_LISTING_FILTERS, missingSale: true })).toBe(1);
  });

  it("keeps an active listing with a partial sale missing details on Active", () => {
    const partial: FilterableListing = { ...tee, missing_sale_data: ["fees"] };
    expect(filterListings([incomplete, partial], "", { ...DEFAULT_LISTING_FILTERS, missingSale: true })).toEqual([partial]);
  });

  it("is off by default", () => {
    expect(filterListings([incomplete, complete, unsold], "", withFilters({ status: "sold" }))).toHaveLength(2);
  });
});

describe("unsent edits", () => {
  const edited: FilterableListing = { ...tee, unsent_edits: true };
  const sent: FilterableListing = { ...tee, unsent_edits: false };

  it("keeps only the listings Vendoo has not been given yet", () => {
    const rows = filterListings([edited, sent], "", { ...DEFAULT_LISTING_FILTERS, unsent: true });
    expect(rows).toEqual([edited]);
  });

  it("counts them for the filter row", () => {
    expect(unsentCount([edited, sent, edited])).toBe(2);
  });

  it("is off by default, so both still show", () => {
    expect(filterListings([edited, sent], "", DEFAULT_LISTING_FILTERS)).toHaveLength(2);
  });

  it("keeps a live listing with unsent edits in Active only", () => {
    const draftTab = { ...DEFAULT_LISTING_FILTERS, status: "draft" as const };
    const activeTab = { ...DEFAULT_LISTING_FILTERS, status: "active" as const };
    expect(filterListings([edited, sent], "", draftTab)).toEqual([]);
    expect(filterListings([edited, sent], "", activeTab)).toEqual([edited, sent]);
  });

  it("counts each listing in exactly one tab", () => {
    const draft: FilterableListing = { ...tee, status: "draft", unsent_edits: true };
    expect(statusCounts([edited, sent, draft])).toEqual({ active: 2, draft: 1 });
  });

  it("leaves a sold item under Sold alone", () => {
    const sold: FilterableListing = { ...tee, status: "sold", unsent_edits: true };
    const draftTab = { ...DEFAULT_LISTING_FILTERS, status: "draft" as const };
    expect(filterListings([sold], "", draftTab)).toEqual([]);
    expect(statusCounts([sold]).draft).toBeUndefined();
  });
});

describe("status tabs", () => {
  // A sale the seller reopened keeps its status but loses settled_at.
  const reopenedSale: FilterableListing = { ...boots, title: "Reopened sale", unsettled_at: "2026-11-01T00:00:00Z" } as FilterableListing;
  const settledSale: FilterableListing = { ...boots, settled_at: "2026-10-01T00:00:00Z" };
  const failed: FilterableListing = { ...draft, title: "Failed send", status: "failed" };
  const sending: FilterableListing = { ...draft, title: "Sending", status: "listing" };
  const mixed = [tee, draft, inProgress, failed, sending, reopenedSale, settledSale];

  it("are Draft, Active and Sold, and anything not live or sold is a draft", () => {
    expect(LISTING_STATUS_TABS).toEqual(["draft", "active", "sold"]);
    expect(statusCounts(mixed)).toEqual({ active: 1, draft: 4, sold: 2 });
    expect(filterListings(mixed, "", withFilters({ status: "draft" }))).toEqual([draft, inProgress, failed, sending]);
  });

  it("name an empty tab after itself", () => {
    expect(emptyTabLabel("draft")).toBe("No draft listings");
    expect(emptyTabLabel("sold")).toBe("No sold listings");
  });

  it("hold every listing exactly once between them", () => {
    const shown = LISTING_STATUS_TABS.flatMap((status) => filterListings(mixed, "", withFilters({ status })));
    expect(shown).toHaveLength(mixed.length);
    expect(new Set(shown).size).toBe(mixed.length);
  });
});

describe("statusForSort", () => {
  it("opens the Sold tab when sorting by sale date", () => {
    expect(statusForSort("sold_desc", "active")).toBe("sold");
  });

  it("keeps the current tab for every other sort", () => {
    expect(statusForSort("price_desc", "active")).toBe("active");
    expect(statusForSort("recent", "sold")).toBe("sold");
  });
});

describe("sold-date sort across shelves", () => {
  it("orders open and finished sold listings together, newest sale first", () => {
    const openSale = { id: "a", title: "Open, older sale", status: "sold", sold_at: "2026-11-01T00:00:00Z" };
    const settledSale = { id: "b", title: "Finished, newer sale", status: "sold", sold_at: "2026-11-05T00:00:00Z", settled_at: "2026-11-05T00:00:00Z" };
    // The sidebar hands the open shelf first, then the finished one.
    expect(sortListings([openSale, settledSale], "sold_desc").map((l) => l.id)).toEqual(["b", "a"]);
  });
});


describe("an item Anteroom recorded as sold", () => {
  const top: FilterableListing = {
    title: "Crop top", status: "sold", created_at: "2026-11-01T00:00:00Z", updated_at: "2026-11-17T00:00:00Z",
    direct_marketplaces: ["poshmark"], sold_marketplaces: ["poshmark"],
  };

  it("is still found by the marketplace it sold on, and is not left to list there", () => {
    const sold = { ...DEFAULT_LISTING_FILTERS, status: "sold" as const };
    expect(filterListings([top], "", { ...sold, marketplaces: ["poshmark"] })).toHaveLength(1);
    expect(filterListings([top], "", { ...sold, marketplaces: ["mercari"] })).toHaveLength(0);
    expect(notListedCount([top])).toBe(0);
    expect(marketplaceCounts([top])).toEqual({ poshmark: 1 });
  });
});

describe("active filter chips and empty-list messaging", () => {
  it("lists every active filter in menu order and matches activeFilterCount", () => {
    const filters = {
      ...DEFAULT_LISTING_FILTERS,
      favorites: true,
      marketplaces: ["ebay", "poshmark"],
      notListed: true,
      notListedMarketplaces: ["mercari", "depop"],
      needsAction: true,
      unsent: true,
      missingSale: true,
      inactive: true,
      priceDrift: true,
      missingSku: true,
      staleDays: 60,
      labels: ["Summer"],
      excludeLabels: ["Consigned"],
    };
    const chips = activeFilterChips(filters);
    expect(chips).toHaveLength(activeFilterCount(filters));
    expect(chips.map((chip) => chip.label)).toEqual([
      "Favorites",
      "Listed on eBay",
      "Listed on Poshmark",
      "Not listed anywhere",
      "Not listed on Mercari",
      "Not listed on Depop",
      "Needs action",
      "Unsent edits",
      "Missing sale details",
      "Inactive",
      "Price inconsistency",
      "Missing SKU",
      "Stale 60+ days",
      "Label: Summer",
      "Exclude label: Consigned",
    ]);
  });

  it("removes one filter chip at a time without clearing sibling filters", () => {
    let current = {
      ...DEFAULT_LISTING_FILTERS,
      status: "draft" as const,
      sort: "price_desc" as const,
      favorites: true,
      marketplaces: ["ebay", "poshmark"],
      notListedMarketplaces: ["mercari", "depop"],
      needsAction: true,
      unsent: true,
      missingSale: true,
      inactive: true,
      priceDrift: true,
      missingSku: true,
      staleDays: 30,
      labels: ["Summer", "Vintage"],
      excludeLabels: ["Consigned"],
    };
    const chips = activeFilterChips(current);
    const mercariChip = chips.find((chip) => chip.key === "not-listed-marketplace:mercari")!;
    current = removeActiveFilter(current, mercariChip);
    expect(current.notListedMarketplaces).toEqual(["depop"]);
    expect(current.marketplaces).toEqual(["ebay", "poshmark"]);
    expect(current.status).toBe("draft");
    expect(current.sort).toBe("price_desc");

    for (const chip of activeFilterChips(current)) {
      current = removeActiveFilter(current, chip);
    }
    expect(activeFilterChips(current)).toEqual([]);
    expect(activeFilterCount(current)).toBe(0);
    expect(current.status).toBe("draft");
    expect(current.sort).toBe("price_desc");
  });

  it("names active filters and search query in the empty-list message", () => {
    const favorites = activeFilterChips({ favorites: true });
    const two = activeFilterChips({ notListedMarketplaces: ["mercari", "depop"] });
    const three = activeFilterChips({ favorites: true, marketplaces: ["ebay"], needsAction: true });

    expect(noMatchingListingsMessage([], "Denim")).toBe('No matching listings for "Denim".');
    expect(noMatchingListingsMessage([], "  Denim  ")).toBe('No matching listings for "Denim".');
    expect(noMatchingListingsMessage(favorites)).toBe("No matching listings for Favorites.");
    expect(noMatchingListingsMessage(two)).toBe(
      "No matching listings for Not listed on Mercari and Not listed on Depop.",
    );
    expect(noMatchingListingsMessage(three)).toBe(
      "No matching listings for Favorites, Listed on eBay, and Needs action.",
    );
    expect(noMatchingListingsMessage(favorites, "Denim")).toBe(
      'No matching listings for "Denim" with Favorites.',
    );
    expect(noMatchingListingsMessage(two, "Denim")).toBe(
      'No matching listings for "Denim" with Not listed on Mercari and Not listed on Depop.',
    );
    expect(noMatchingListingsMessage([])).toBe("No matching listings");
  });
});

describe("sort and facet passes", () => {
  it("parses sort timestamps once per listing", () => {
    const rows = Array.from({ length: 200 }, (_, index) => ({
      ...tee,
      id: `row-${index}`,
      created_at: `2026-01-${String((index % 28) + 1).padStart(2, "0")}T00:00:00Z`,
      updated_at: `2026-02-${String((index % 28) + 1).padStart(2, "0")}T00:00:00Z`,
    }));
    const parse = vi.spyOn(Date, "parse");
    try {
      for (const sort of ["created_desc", "created_asc", "modified_desc", "modified_asc", "stalest", "freshest", "sold_desc"] as const) {
        parse.mockClear();
        sortListings(rows, sort);
        expect(parse.mock.calls.length).toBeLessThanOrEqual(rows.length);
      }
    } finally {
      parse.mockRestore();
    }
  });

  it("computes marketplace options and label facets in one pass with the same output", () => {
    const preferred = ["ebay", "poshmark", "mercari"];
    expect(marketplaceOptionSets(inventory, preferred)).toEqual({
      listed: marketplaceOptions(inventory, preferred, false),
      missing: marketplaceOptions(inventory, preferred, true),
    });
    expect(labelFacets(inventory)).toEqual({ labels: labelOptions(inventory), counts: labelCounts(inventory) });
    const carried = marketplaceCounts(inventory);
    expect(notListedOnCounts(inventory, preferred, carried)).toEqual(notListedOnCounts(inventory, preferred));
  });
});

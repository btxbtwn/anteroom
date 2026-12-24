import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { InventoryImport } from "./InventoryImport";
import { clearImportAll, importAllRun, startImportAll, type Importer } from "../importAll";

const { useQuery, useMutation } = vi.hoisted(() => ({ useQuery: vi.fn(), useMutation: vi.fn() }));
vi.mock("@tanstack/react-query", () => ({ keepPreviousData: (prev: unknown) => prev, useQuery, useMutation, useQueryClient: () => ({ invalidateQueries: vi.fn() }) }));

beforeEach(() => {
  useMutation.mockReturnValue({ mutate: vi.fn(), isPending: false });
  useQuery.mockReturnValue({ isSuccess: true, data: { total: 2, has_more: false, rows: [
    { id: "123456789012", title: "Already saved coat", price: "45.50", quantity: 3, conversation_id: "local-coat", reason: null },
    { id: "123456789013", title: "Shirt with variations", price: "20.00", quantity: 5, conversation_id: null,
      reason: "Variation listings are not supported by this import yet." },
  ] } });
});

describe("direct eBay inventory import", () => {
  it("shows existing and unsupported listings without offering to publish or replace them", () => {
    const html = renderToStaticMarkup(<InventoryImport marketplace="ebay" accountKey="seller:connection-one" onOpenListing={vi.fn()} />);
    expect(html).toContain("Already saved coat");
    expect(html).toContain("Open item");
    expect(html).toContain("3 available");
    expect(html).toContain("Variation listings are not supported");
    expect(html).toContain("does not change or publish listings");
    expect(html).not.toContain("Open in Vendoo");
    const checkbox = (name: string) => html.match(new RegExp(`<[^>]*role="checkbox"[^>]*aria-label="${name}"[^>]*>`))?.[0];
    expect(checkbox("Select Already saved coat")).toContain('aria-disabled="true"');
    expect(checkbox("Select Shirt with variations")).toContain('aria-disabled="true"');
  });

  it("keeps manual import available when loading the active list fails", () => {
    useQuery.mockReturnValue({ error: new Error("The active list could not be read.") });
    const html = renderToStaticMarkup(<InventoryImport marketplace="ebay" accountKey="seller:connection-one" onOpenListing={vi.fn()} />);
    expect(html).toContain("The active list could not be read.");
    expect(html).toContain("eBay listing ID");
    expect(html).toContain("Import listing");
  });

  it("offers a stop after the current listing while importing", () => {
    useMutation.mockReturnValue({ mutate: vi.fn(), isPending: true });
    const html = renderToStaticMarkup(<InventoryImport marketplace="ebay" accountKey="seller:connection-one" onOpenListing={vi.fn()} />);
    expect(html).toContain("Stop after this listing");
    expect(html).toContain("Importing listings and photos");
  });
});

describe("direct Etsy inventory import", () => {
  it("uses Etsy's endpoint and separates its account cache from eBay", async () => {
    const { api } = await import("../api/client");
    const candidates = vi.spyOn(api.etsy, "importCandidates").mockResolvedValue({ rows: [], page: 1, total: 0, has_more: false });
    const html = renderToStaticMarkup(<InventoryImport marketplace="etsy" accountKey="42:1" onOpenListing={vi.fn()} />);
    expect(html).toContain("Etsy listing ID");
    expect(html).toContain("active physical Etsy listings in USD without variations");
    expect(html).toContain('pattern="[1-9][0-9]{0,19}"');
    const options = useQuery.mock.calls[useQuery.mock.calls.length - 1][0];
    expect(options.queryKey).toEqual(["inventory-import", "etsy", "42:1", 1]);
    await options.queryFn();
    expect(candidates).toHaveBeenCalledWith(1);
    candidates.mockRestore();
  });

  it("routes selected imports exclusively to Etsy", async () => {
    const { api } = await import("../api/client");
    const submit = vi.spyOn(api.etsy, "importListing").mockRejectedValue(new Error("Unsupported variation listing"));
    const ebay = vi.spyOn(api.ebay, "importListing");
    renderToStaticMarkup(<InventoryImport marketplace="etsy" accountKey="42:1" onOpenListing={vi.fn()} />);
    await useMutation.mock.calls[useMutation.mock.calls.length - 1][0].mutationFn([{ id: "555" }]);
    expect(submit).toHaveBeenCalledWith("555");
    expect(ebay).not.toHaveBeenCalled();
    submit.mockRestore();
    ebay.mockRestore();
  });
});

describe("Chrome marketplace inventory import", () => {
  it("asks the seller to review a likely match instead of selecting it with the page", () => {
    useQuery.mockReturnValue({ isSuccess: true, data: { total: null, has_more: true, next_cursor: "next-1", rows: [
      { id: "bbbbbbbbbbbbbbbbbbbbbbbb", title: "Denim jacket", price: "45.00", quantity: 1, conversation_id: null, reason: null,
        match: { conversation_id: "local-jacket", title: "Levi's denim jacket", score: 0.9, price: 80, price_differs: true } },
    ] } });
    const html = renderToStaticMarkup(<InventoryImport marketplace="poshmark" accountKey="poshmark" onOpenListing={vi.fn()} />);
    expect(html).toContain("Poshmark listing link or ID");
    expect(html).toContain("Reads your Poshmark closet through Chrome");
    expect(html).toContain("Looks like “Levi&#x27;s denim jacket” in Anteroom (priced $80 there)");
    expect(html).toContain("Link to this item");
    expect(html).toContain("does not change or publish listings");
    // "Select this page" has nothing to select: the only row waits for review.
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Select this page<\/button>/);
  });

  it("reads Chrome pages by cursor and links a reviewed match through the Chrome import", async () => {
    const { api } = await import("../api/client");
    const candidates = vi.spyOn(api.chromeImport, "importCandidates").mockResolvedValue({ rows: [], total: null, has_more: false, next_cursor: null });
    const submit = vi.spyOn(api.chromeImport, "importListing").mockResolvedValue({
      conversation_id: "local-jacket", listing_id: "4401", reused: true, linked: true, photo_count: 3, warnings: [] });
    const etsy = vi.spyOn(api.etsy, "importListing");
    renderToStaticMarkup(<InventoryImport marketplace="mercari" accountKey="mercari" onOpenListing={vi.fn()} />);
    const options = useQuery.mock.calls[useQuery.mock.calls.length - 1][0];
    expect(options.queryKey).toEqual(["inventory-import", "mercari", "mercari", 1, null]);
    await options.queryFn();
    expect(candidates).toHaveBeenCalledWith("mercari", null);
    const mutation = useMutation.mock.calls[useMutation.mock.calls.length - 1][0];
    await mutation.mutationFn([{ id: "4401", link: "local-jacket" }, { id: "4402" }]);
    expect(submit).toHaveBeenNthCalledWith(1, "mercari", "4401", "local-jacket");
    expect(submit).toHaveBeenNthCalledWith(2, "mercari", "4402", undefined);
    expect(etsy).not.toHaveBeenCalled();
    candidates.mockRestore();
    submit.mockRestore();
    etsy.mockRestore();
  });
});

describe("linking matches to existing items", () => {
  const match = (id: string) => ({ conversation_id: id, title: `Item ${id}`, score: 0.9, price: 20, price_differs: false });

  it("links every one-to-one match on the page in one step, leaving shared matches for review", () => {
    const mutate = vi.fn();
    useMutation.mockReturnValue({ mutate, isPending: false });
    useQuery.mockReturnValue({ isSuccess: true, data: { total: 4, has_more: false, rows: [
      { id: "100000001", title: "Coat", price: "20.00", quantity: 1, conversation_id: null, reason: null, match: match("a") },
      { id: "100000002", title: "Shirt", price: "20.00", quantity: 1, conversation_id: null, reason: null, match: match("b") },
      { id: "100000003", title: "Shirt too", price: "20.00", quantity: 1, conversation_id: null, reason: null, match: match("b") },
      { id: "100000004", title: "Saved", price: "20.00", quantity: 1, conversation_id: "c", reason: null, match: null },
    ] } });
    const html = renderToStaticMarkup(<InventoryImport marketplace="ebay" accountKey="seller" onOpenListing={vi.fn()} />);
    expect(html).toContain("Link matches on this page (1)");
    expect(html).toContain("Link to this item");
  });

  it("sends an eBay link to the eBay import", async () => {
    const { api } = await import("../api/client");
    const submit = vi.spyOn(api.ebay, "importListing").mockResolvedValue({
      conversation_id: "a", listing_id: "100000001", reused: true, linked: true, photo_count: 2, warnings: [] });
    renderToStaticMarkup(<InventoryImport marketplace="ebay" accountKey="seller" onOpenListing={vi.fn()} />);
    await useMutation.mock.calls[useMutation.mock.calls.length - 1][0].mutationFn([{ id: "100000001", link: "a" }]);
    expect(submit).toHaveBeenCalledWith("100000001", "a");
    submit.mockRestore();
  });
});

describe("import all active listings", () => {
  afterEach(() => clearImportAll());
  const never: Importer = { candidates: () => new Promise(() => {}), importListing: () => new Promise(() => {}), importNew: () => new Promise(() => {}) };

  it("offers to import everything without publishing anything", () => {
    const html = renderToStaticMarkup(<InventoryImport marketplace="poshmark" accountKey="me" onOpenListing={vi.fn()} />);
    expect(html).toContain("Import all active listings");
    expect(html).toContain("does not change or publish listings");
  });

  it("shows a running import with a stop, and pauses the page-by-page actions", () => {
    startImportAll("poshmark:me", "poshmark", never, vi.fn());
    const html = renderToStaticMarkup(<InventoryImport marketplace="poshmark" accountKey="me" onOpenListing={vi.fn()} />);
    expect(html).toContain("Importing page 1… 0 imported · 0 already in Anteroom");
    expect(html).toContain("Stop after this listing");
    expect(html).not.toContain("Import all active listings");
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Import selected/);
  });

  it("lists the look-alikes the server holds for the seller to link, import as new, reject, or compare", async () => {
    const match = { conversation_id: "local-coat", title: "Wool coat", score: 0.9, price: 40, price_differs: true };
    startImportAll("mercari:me", "mercari", {
      candidates: async () => ({ total: 1, has_more: false, account: "me", rows: [{ id: "m1", title: "Grey wool coat", price: "45.00", quantity: 1,
        reason: null, conversation_id: null, match }] }),
      importListing: vi.fn(), importNew: vi.fn(async () => ({ conversation_id: null, listing_id: "m1", match })),
    }, vi.fn());
    await vi.waitFor(() => expect(importAllRun("mercari:me")?.status).toBe("done"));
    const page = useQuery.getMockImplementation();
    useQuery.mockImplementation((options: { queryKey: string[] }) => options.queryKey[0] === "import-reviews"
      ? { isSuccess: true, data: { reviews: [{ id: "r1", marketplace: "mercari", listing_id: "m1", title: "Grey wool coat", price: "45.00",
        url: null, held_at: null, reason: "The titles read 90% alike.", match: { ...match, photo_count: 3 } }] } }
      : { isSuccess: true, data: { total: 0, has_more: false, rows: [] } });
    const html = renderToStaticMarkup(<InventoryImport marketplace="mercari" accountKey="me" onOpenListing={vi.fn()} />);
    useQuery.mockImplementation(page ?? (() => undefined));
    expect(html).toContain("Finished 1 page. 0 imported · 0 already in Anteroom · 1 to review");
    expect(html).toContain("1 listing looks like an item already in Anteroom");
    expect(html).toContain("Looks like “Wool coat” (priced $40 in Anteroom) · $45.00 on Mercari");
    for (const label of ["Compare", "Not the same item", "Import as new", "Link to this item", "Import all again"]) expect(html).toContain(label);
  });

  it("shows look-alikes held earlier without a run in this tab", () => {
    useQuery.mockImplementation((options: { queryKey: string[] }) => options.queryKey[0] === "import-reviews"
      ? { isSuccess: true, data: { reviews: [{ id: "r1", marketplace: "poshmark", listing_id: "p1", title: "Coat", price: "40.00", url: null,
        held_at: null, reason: "The titles read 90% alike.", match: { conversation_id: "local-coat", title: "Wool coat", score: 0.9, price: 40,
          price_differs: false, photo_count: 2 } }] } }
      : { isSuccess: true, data: { total: 0, has_more: false, rows: [] } });
    const html = renderToStaticMarkup(<InventoryImport marketplace="poshmark" accountKey="me" onOpenListing={vi.fn()} />);
    expect(html).toContain("1 listing looks like an item already in Anteroom");
    expect(html).toContain("Not the same item");
  });

  it("shows one error per message instead of one per listing", async () => {
    const rows = ["a", "b", "c"].map((id) => ({ id, title: `Item ${id}`, price: "10.00", quantity: 1, reason: null, conversation_id: null, match: null }));
    const importNew = vi.fn().mockRejectedValueOnce(new Error("Photo download failed.")).mockRejectedValueOnce(new Error("Photo download failed."))
      .mockRejectedValueOnce(new Error("Not your listing."));
    startImportAll("ebay:me", "ebay", { candidates: async () => ({ total: 3, has_more: false, rows }), importListing: vi.fn(), importNew }, vi.fn());
    await vi.waitFor(() => expect(importAllRun("ebay:me")?.status).toBe("done"));
    const html = renderToStaticMarkup(<InventoryImport marketplace="ebay" accountKey="me" onOpenListing={vi.fn()} />);
    expect(html).toContain("2 listings: Photo download failed.");
    expect(html).toContain("Item c: Not your listing.");
    expect(html).toContain("3 failed");
  });

  it("shows what imported listings still need, once per message", async () => {
    const rows = ["a", "b"].map((id) => ({ id, title: `Item ${id}`, price: "10.00", quantity: 1, reason: null, conversation_id: null, match: null }));
    const warning = "The marketplace did not provide photos. Add photos before crosslisting.";
    const importNew = vi.fn(async (id: string) => ({ conversation_id: `local-${id}`, listing_id: id, reused: false, photo_count: 0, warnings: [warning] }));
    startImportAll("etsy:me", "etsy", { candidates: async () => ({ total: 2, has_more: false, rows }), importListing: vi.fn(), importNew }, vi.fn());
    await vi.waitFor(() => expect(importAllRun("etsy:me")?.status).toBe("done"));
    const html = renderToStaticMarkup(<InventoryImport marketplace="etsy" accountKey="me" onOpenListing={vi.fn()} />);
    expect(html).toContain(`2 listings: ${warning}`);
    expect(html).toContain("2 imported");
  });

  it("pauses linking a page's suggested match while import all runs", () => {
    useQuery.mockReturnValue({ isSuccess: true, data: { total: 1, has_more: false, rows: [{ id: "p1", title: "Coat", price: "40.00", quantity: 1,
      reason: null, conversation_id: null, match: { conversation_id: "local-coat", title: "Wool coat", score: 0.9, price: 40, price_differs: false } }] } });
    startImportAll("poshmark:me", "poshmark", never, vi.fn());
    const html = renderToStaticMarkup(<InventoryImport marketplace="poshmark" accountKey="me" onOpenListing={vi.fn()} />);
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Link to this item/);
  });
});

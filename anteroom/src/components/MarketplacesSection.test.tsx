import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { MarketplaceHistoryEvent, MarketplaceListings } from "../api/marketplaceListings";
import type { ListingData } from "../api/types";
import type { MissingField, NativeDraft, NativeDrafts, PreflightGap } from "../api/nativeMarketplaces";
import { ApiRequestError } from "../api/transport";
import { MarketplacesLayout, MarketplacesSection, askChatPrompt, listChoice, markListedPrefill, relinkAfterDeletedRefusal, reconnectText, rowStatus } from "./MarketplacesSection";
import { deletable } from "./marketplaceDelist";
import { readyMarketplaces } from "./ListEverywhereDialog";
import { waitlist } from "./MarketplaceActivity";

import { StructuredEditor } from "./ListingEditor";

const { useQuery, useMutation } = vi.hoisted(() => ({ useQuery: vi.fn(), useMutation: vi.fn() }));
vi.mock("@tanstack/react-query", async original => ({
  ...await original<typeof import("@tanstack/react-query")>(),
  useQuery, useMutation, useQueryClient: () => ({ invalidateQueries: vi.fn(), setQueryData: vi.fn() }),
}));

// Menus stay closed in static markup. A test that reads what a menu offers, and
// in what order, sets menus.open to render every menu's items inline.
const menus = vi.hoisted(() => ({ open: false }));
vi.mock("./ui/menu", async () => {
  const { cloneElement, isValidElement } = await import("react");
  type Props = { children?: React.ReactNode; render?: React.ReactElement; variant?: string; disabled?: boolean };
  return {
    Menu: ({ children }: Props) => <>{children}</>,
    MenuTrigger: ({ render, children }: Props) => isValidElement(render) ? cloneElement(render, {}, children) : <button type="button">{children}</button>,
    MenuPopup: ({ children }: Props) => menus.open ? <div role="menu">{children}</div> : null,
    MenuItem: ({ children, variant, disabled }: Props) => <div role="menuitem" data-variant={variant} aria-disabled={disabled || undefined}>{children}</div>,
    MenuSeparator: () => <hr />,
    MenuGroup: ({ children }: Props) => <div role="group">{children}</div>,
    MenuGroupLabel: ({ children }: Props) => <div data-group-label="">{children}</div>,
  };
});

function withMenus(draw: () => string): string {
  menus.open = true;
  try { return draw(); } finally { menus.open = false; }
}

const live = { url: "https://www.mercari.com/us/item/m70565754838", listing_id: "m70565754838", source: "vendoo", sold_here: false, state: "live" } as const;

/** The server always sends ``missing``; fixtures about other things leave it out. */
function withMissing(preflight?: { marketplaces: Record<string, { ready: boolean; gaps: PreflightGap[]; missing?: MissingField[] }> }) {
  return preflight && { ...preflight, marketplaces: Object.fromEntries(Object.entries(preflight.marketplaces)
    .map(([id, check]) => [id, { ...check, missing: check.missing ?? [] }])) };
}

function render(drafts: NativeDrafts, listings: MarketplaceListings = {}, { error = null as Error | null, pending = false, etsyEligible = true,
  etsyReady = false, selected = "", notes = undefined as string[] | undefined,
  onAskChat = undefined as ((text: string) => void) | undefined, onEditField = undefined as ((field: string) => void) | undefined,
  onOpenConnections = undefined as ((targetId?: string) => void) | undefined,
  preflight = { marketplaces: {} } as { marketplaces: Record<string, { ready: boolean; gaps: PreflightGap[]; missing?: MissingField[] }> } | undefined,
  preflightMissing = false, preflightPlaceholder = false, preflightError = false, preflightFetching = undefined as boolean | undefined,
  nativeFields = [] as { key: string; path: string; label: string; value: string; required: boolean; options: string[] }[],
  listing = {} as ListingData, agentLocks = [] as string[], revisionId = "current" as string | null,
  schedule = undefined as { ready_to_list: boolean; scheduled_publish_at: string | null; draft_hold_reason?: string | null } | undefined,
  historyEvents = [] as MarketplaceHistoryEvent[] } = {}) {
  useQuery.mockImplementation(({ queryKey }: { queryKey: string[] }) =>
    queryKey[0] === "native-marketplaces" ? { data: drafts, error, isError: Boolean(error), isPending: false }
    : queryKey[0] === "native-editor-form" ? { data: { marketplace: selected, native: true, fields: nativeFields, notes: notes ?? [] } }
    : queryKey[0] === "marketplace-listings" ? { data: listings, error: null, isPending: false }
    : queryKey[0] === "marketplace-history" ? { data: { history: [], events: historyEvents }, error: null, isPending: false }
    : queryKey[0] === "etsy-listing-defaults" ? { data: etsyReady ? { shipping_profile_id: "1", readiness_state_id: "2", return_policy_id: "3" } : {}, isSuccess: true, isPending: false }
    : queryKey[0] === "draft-schedule" ? { data: schedule, isLoading: false }
    : queryKey[0] === "native-preflight" ? { data: preflightMissing ? undefined : withMissing(preflight), isPending: preflightMissing, isPlaceholderData: preflightPlaceholder, isFetching: preflightFetching ?? preflightPlaceholder, isError: preflightError }
    : { data: { shipping: [], processing: [] }, isPending: false, error: null });
  useMutation.mockReturnValue({ mutate: vi.fn(), isPending: pending, error: null, variables: { marketplace: "depop", kind: "draft" } });
  if (notes) return renderToStaticMarkup(
    <MarketplacesLayout convId="item" revisionId="current" title="Tee" disabled={false} etsyEligible={etsyEligible}
      ids={["general", "mercari"]} selected={selected} onSelect={() => {}} onEditField={onEditField} onAskChat={onAskChat}>
      <StructuredEditor convId="item" listing={listing} tab={selected} target={null} onChange={() => {}} onAskChat={onAskChat} agentLocks={agentLocks} />
    </MarketplacesLayout>,
  );
  return renderToStaticMarkup(<MarketplacesSection convId="item" revisionId={revisionId} title="Tee" disabled={false} etsyEligible={etsyEligible}
    selected={selected} onAskChat={onAskChat} onEditField={onEditField} onOpenConnections={onOpenConnections} />);
}

function row(html: string, name: string) {
  const start = html.indexOf(`<li aria-label="${name}"`);
  return html.slice(start, html.indexOf("</li>", start));
}
const disabledButton = (html: string, label: string) => new RegExp(`<button[^>]*disabled=""[^>]*>${label}</button>`).test(html);
const enabledButton = (html: string, label: string) => new RegExp(`<button(?![^>]*disabled="")[^>]*>(?:<svg\\b[^>]*>.*?</svg>)?${label}</button>`).test(html);

describe("marketplaces section", () => {
  beforeEach(() => vi.clearAllMocks());

  it("omits the persistent Chrome requirement from marketplace actions", () => {
    expect(render({}, {}, { selected: "mercari" })).not.toContain("Requires desktop Chrome with the Bridge extension connected");
    expect(render({}, {}, { selected: "ebay" })).not.toContain("Requires desktop Chrome with the Bridge extension connected");
  });

  it("shows a listing failure after an earlier delist in plain English", () => {
    const html = render({ depop: { state: "not_saved", error: "Depop needs a parcel size.", marketplace_message: "parcel_size is required" } },
      { depop: { ...live, state: "deleted" } }, { selected: "depop", onEditField: vi.fn() });
    expect(html).toContain("Not listed");
    expect(html).toContain("Depop needs a parcel size.");
    expect(html).toContain("Depop said: Package size is required.");
    expect(html).not.toContain("parcel_size");
    expect(enabledButton(html, "Edit Package size")).toBe(true);
  });

  it("waits for the saved listing before offering List", () => {
    // A slow listing read leaves no revision to send yet; List must not answer "Fill in the listing first."
    const loading = render({}, {}, { selected: "ebay", revisionId: null });
    expect(disabledButton(loading, "List…")).toBe(true);
    expect(loading).not.toContain("Save draft");
    const loaded = render({}, {}, { selected: "ebay" });
    expect(enabledButton(loaded, "List…")).toBe(true);
    expect(loaded).not.toContain("Save draft");
    // List everywhere stays in place, disabled, rather than disappearing while the listing loads.
    const listEverywhere = /<button[^>]*title="List on [^"]*"[^>]*>/;
    expect(loading.match(listEverywhere)?.[0]).toContain('disabled=""');
    expect(loaded.match(listEverywhere)?.[0]).not.toContain('disabled=""');
  });

  it("keeps List available when local field checks are incomplete or unavailable", () => {
    for (const options of [
      { preflightMissing: true }, { preflightPlaceholder: true }, { preflightError: true },
      { preflight: { marketplaces: { mercari: { ready: false, gaps: [
        { field: "mercari_specifics.size", message: "Size needs review.", blocking: true },
      ] } } } },
    ]) {
      expect(enabledButton(render({}, {}, { selected: "mercari", ...options }), "List…")).toBe(true);
    }
  });

  it("reloads the editor when a refill saves a new definition for the same category", () => {
    const queryKey = (options: { label: string }) => {
      render({}, {}, { selected: "mercari", notes: [], listing: {
        direct_category_ids: { mercari: "2008" },
        _native_forms: { mercari: { fields: [{ path: "mercari_specifics.shippingClassId", options: [options.label] }] } },
      } });
      return [...useQuery.mock.calls].reverse().find(([arg]) => arg.queryKey[0] === "native-editor-form")?.[0].queryKey;
    };
    const before = queryKey({ label: "Old label" });
    const after = queryKey({ label: "Current label" });
    expect(before.slice(0, 4)).toEqual(after.slice(0, 4));
    expect(before).not.toEqual(after);
  });

  it.each(["placeholder", "error"])("hides previous revision field warnings during %s checks while allowing List", (state) => {
    const message = "Brand: Required field is empty.";
    const options = {
      selected: "mercari", notes: [] as string[],
      preflight: { marketplaces: { mercari: { ready: false, gaps: [
        { field: "mercari_specifics.brand", message, blocking: true },
      ] } } },
    };
    expect(render({}, {}, options)).toContain(message);
    const html = render({}, {}, { ...options,
      preflightPlaceholder: state === "placeholder", preflightError: state === "error",
    });
    expect(html).not.toContain(message);
    expect(enabledButton(html, "List…")).toBe(true);
    const withField = { ...options, nativeFields: [{ key: "mercari_specifics.brand", path: "mercari_specifics.brand",
      label: "Brand", value: "Anne Klein", required: true, options: [] as string[] }] };
    expect(render({}, {}, withField)).toContain(message);
    expect(render({}, {}, { ...withField,
      preflightPlaceholder: state === "placeholder", preflightError: state === "error",
    })).not.toContain(message);
  });

  it("deduplicates repeated category errors in the summary and form notes", () => {
    const message = "That Mercari category has subcategories. Choose the most specific one.";
    const html = render({}, {}, { selected: "mercari", notes: [message, `  ${message}  `, "A separate form note."],
      onEditField: vi.fn(), preflight: { marketplaces: { mercari: { ready: false, gaps: [
        { field: "marketplace_category_ids.mercari", message, blocking: true },
        { field: "direct_category_ids.mercari", message, blocking: true },
        { field: "title", message: "Mercari needs a title.", blocking: true },
      ] } } },
    });
    expect(html.split(message)).toHaveLength(2);
    expect(html).toContain("Mercari needs a title.");
    expect(html).toContain("A separate form note.");
    expect(html).not.toContain("Fix Title");
    expect(enabledButton(html, "List…")).toBe(true);
    const standalone = render({}, {}, { selected: "mercari", notes: [message, message] });
    expect(standalone.split(message)).toHaveLength(2);
  });

  it("offers Fix with Ant once for a category error reported by checks and form notes", () => {
    const message = "That Mercari category has subcategories. Choose the most specific one.";
    const options = { selected: "mercari", notes: [message, message], onAskChat: vi.fn() };
    for (const preflight of [
      { marketplaces: { mercari: { ready: true, gaps: [] } } },
      { marketplaces: { mercari: { ready: false, gaps: [{ field: "marketplace_category_ids.mercari", message, blocking: true }] } } },
    ]) {
      const html = render({}, {}, { ...options, preflight });
      expect(html.split(message)).toHaveLength(2);
      expect(enabledButton(html, "Fix with Ant")).toBe(true);
      expect(html.match(/>Fix with Ant<\/button>/g)).toHaveLength(1);
    }
  });

  it("offers Fix with Ant for category refusals without an error code and changed form schemas", () => {
    for (const error_code of [undefined, "schema_drift"] as const) {
      const html = render({ mercari: { state: "draft", error: "Choose a more specific category.", error_code } }, {},
        { selected: "mercari", onAskChat: vi.fn() });
      expect(enabledButton(html, "Fix with Ant")).toBe(true);
    }
  });

  it("does not repeat a query error as the selected draft error or a form note", () => {
    const message = "Mercari refused this category.";
    const html = render({ mercari: { state: "draft", error: message, marketplace_message: message } }, {},
      { selected: "mercari", error: new Error(message), notes: [message] });
    expect(html.split(message)).toHaveLength(2);
  });

  it("allows List while the current revision is being checked", () => {
    for (const state of [{ preflightMissing: true }, { preflightPlaceholder: true }, { preflightError: true }]) {
      const html = render({}, {}, { selected: "mercari", ...state });
      expect(enabledButton(html, "List…")).toBe(true);
    }
  });

  it("shows one row per marketplace in a fixed order with a status", () => {
    const html = render({});
    const names = [...html.matchAll(/<li aria-label="([^"]+)"/g)].map((match) => match[1]);
    expect(names).toEqual(["eBay", "Etsy", "Poshmark", "Mercari", "Depop"]);
    expect(html).not.toContain("Facebook");
    expect(row(html, "eBay")).toContain("Not listed");
    // Ordinary "not listed" stays in the row for assistive tech, not as a second line on every marketplace.
    expect(row(html, "eBay")).not.toContain('role="status"');
  });

  it("puts the selected marketplace's actions beside its form, and lists Poshmark in one step", () => {
    const html = withMenus(() => render({}, {}, { selected: "poshmark" }));
    expect(row(html, "Poshmark")).toContain('aria-current="true"');
    expect(enabledButton(html, "List…")).toBe(true);
    expect(html).not.toContain("Save draft");
    expect(html).not.toContain("Publish…");
    expect(row(render({ poshmark: { state: "draft", revision_id: "current", draft_url: "https://poshmark.com/edit-listing/x" } }), "Poshmark")).toContain("Draft");
  });

  it("shows existing remote drafts and unsaved draft edits without a Save draft button", () => {
    const mercari = withMenus(() => render({}, {}, { selected: "mercari" }));
    expect(enabledButton(mercari, "List…")).toBe(true);
    expect(mercari).not.toContain("Save draft");
    expect(mercari).not.toContain("Publish…");
    const saved = render({ mercari: { state: "draft", revision_id: "current", draft_url: "https://www.mercari.com/sell/draft/x/" } }, {}, { selected: "mercari" });
    expect(row(saved, "Mercari")).toContain("Draft");
    expect(saved).not.toContain("Draft saved");
    expect(saved).not.toContain("Open draft");
    expect(saved).not.toContain("Save draft");
    expect(enabledButton(saved, "List…")).toBe(true);
    const stale = render({ depop: { state: "draft", revision_id: "older", draft_url: "https://www.depop.com/sellinghub/drafts/edit/1/" } }, {}, { selected: "depop" });
    expect(row(stale, "Depop")).toContain("Draft");
    expect(stale).toContain("Changes in Anteroom have not been saved");
    expect(stale).not.toContain("Save changes");
    expect(stale).not.toContain("Save draft");
    expect(enabledButton(stale, "List…")).toBe(true);
  });

  it("offers a result check instead of repeating an uncertain write", () => {
    const html = render({ mercari: { state: "unknown", verification: "checking", revision_id: "current" } }, {}, { selected: "mercari" });
    expect(row(html, "Mercari")).toContain("Checking Mercari");
    expect(row(html, "Mercari")).not.toContain('role="status"');
    expect(row(html, "Mercari")).toContain("focus-visible:ring-2 focus-visible:ring-ring");
    expect(html).toContain("You can leave this listing");
    expect(html).not.toContain("Check result");
    expect(html).not.toContain('aria-label="View on Mercari"');
    expect(html).not.toContain("Publish…");
  });

  it("keeps a failed marketplace draft save separate from the List action", () => {
    const html = render({ mercari: { state: "not_saved", action: "save_draft", error: "Mercari timed out.", error_code: "network" } },
      {}, { selected: "mercari" });
    expect(html).toContain("Mercari timed out.");
    expect(enabledButton(html, "List…")).toBe(true);
    expect(html).not.toContain("Try again…");
    expect(html).not.toContain("Try saving draft again");
  });

  it("links to the original listing while a delist is unconfirmed", () => {
    const url = "https://www.depop.com/products/shop-original-tee/";
    const drafts: NativeDrafts = { depop: { state: "unknown", running: false } };
    const original = { ...live, url, listing_id: "shop-original-tee", state: "failed" } as const;
    const html = render(drafts, { depop: original }, { selected: "depop" });
    expect(row(html, "Depop")).toContain("Unconfirmed");
    expect(html).toContain('aria-label="View on Depop"');
    expect(html).toContain(`href="${url}"`);
    expect(enabledButton(html, "Check result")).toBe(false);
    const deleted = render(drafts, { depop: { ...original, state: "deleted" } }, { selected: "depop" });
    expect(deleted).not.toContain(`href="${url}"`);
  });


  it("asks for Etsy's shop defaults in Settings instead of per listing", () => {
    const html = render({}, {}, { selected: "etsy" });
    expect(html).not.toContain("Shipping profile");
    expect(html).toContain("Settings → Connections");
    expect(enabledButton(html, "List…")).toBe(true);
  });

  it("warns about Etsy eligibility once, without disabling List", () => {
    const message = "Etsy generally requires vintage (20+ years), handmade or craft supplies. If it is vintage or handmade, set When made.";
    const html = render({}, {}, { etsyEligible: false, etsyReady: true, selected: "etsy",
      preflight: { marketplaces: { etsy: { ready: false, gaps: [{ field: "etsy_specifics.when_made", message, blocking: true }] } } } });
    // Short enough for the narrow rail, and named in full by the row's tooltip.
    expect(row(html, "Etsy")).toContain(">May not qualify<");
    expect(row(html, "Etsy")).toContain('title="May not qualify"');
    expect(html.split("Etsy generally requires").length - 1).toBe(1);
    expect(enabledButton(html, "List…")).toBe(true);
  });


  it("shows progress and Cancel while a List runs, and offers Check or Reset once it is unconfirmed", () => {
    const running = render({ mercari: { state: "publishing", running: true, progress: { step: "publish", label: "Publishing", index: 1, total: 2 } } },
      {}, { selected: "mercari" });
    expect(row(running, "Mercari")).toContain("Listing…");
    expect(running).toContain("Publishing…");
    expect(enabledButton(running, "Cancel")).toBe(true);
    expect(running).not.toContain("List…");
    const lost = render({ mercari: { state: "unknown", verification: "waiting_for_chrome", running: false, error: "Chrome has not said whether this Mercari action finished.",
      error_code: "uncertain" } }, {}, { selected: "mercari" });
    expect(row(lost, "Mercari")).toContain("Waiting for Chrome");
    expect(enabledButton(lost, "I checked it myself…")).toBe(false);
    // A busy state no job is running any more is unconfirmed, not a spinner.
    const orphan = render({ depop: { state: "saving", running: false } }, {}, { selected: "depop" });
    expect(row(orphan, "Depop")).toContain("Unconfirmed");
  });

  it("keeps List open on another marketplace while one is listing", () => {
    const html = render({ mercari: { state: "publishing", running: true } }, {}, { selected: "poshmark" });
    expect(row(html, "Mercari")).toContain("Listing…");
    expect(enabledButton(html, "List…")).toBe(true);
  });

  it("shows a List that waits for a busy marketplace as Waiting, with Cancel instead of List", () => {
    waitlist.add({ convId: "item", title: "Tee", marketplace: "depop", kind: "list", revisionId: "current" });
    try {
      const html = render({}, {}, { selected: "depop" });
      expect(row(html, "Depop")).toContain("Waiting for Depop");
      expect(html).toContain("List starts when Depop finishes its current action.");
      expect(enabledButton(html, "Cancel")).toBe(true);
      expect(html).not.toContain("List…");
      expect(html).not.toContain('role="alert"');
    } finally {
      for (const item of waitlist.snapshot()) waitlist.remove(item.id);
    }
  });

  it("shows plain-English marketplace errors and actionable buttons for every error state", () => {
    const fields = [{ field: "ebay_specifics.category_specifics.Color", message: "eBay needs Color." }];
    const missing = render({ ebay: { state: "not_saved", error: "eBay needs Color.", error_code: "missing_fields", error_fields: fields,
      marketplace_message: "25002: A user error has occurred. Color is missing." } }, {}, { selected: "ebay", onAskChat: vi.fn(), onEditField: vi.fn() });
    expect(missing).toContain("eBay said: Color is missing.");
    expect(missing).not.toContain("25002:");
    expect(enabledButton(missing, "Edit Color")).toBe(true);
    const location = render({ ebay: { state: "not_saved", error: "Choose the inventory location.", error_code: "missing_fields",
      error_fields: [{ field: "settings.ebay.merchant_location_key", message: "Choose the inventory location." }] } },
      {}, { selected: "ebay", onEditField: vi.fn() });
    expect(enabledButton(location, "Edit Inventory location")).toBe(true);
    // Depop's shipping refusal opens the Package size row, the form's own name for it.
    const shipping = render({ depop: { state: "draft", error: "Depop needs shipping.", error_code: "missing_fields",
      error_fields: [{ field: "depop_specifics.parcelSize", message: "Depop needs shipping" }] } },
      {}, { selected: "depop", onEditField: vi.fn() });
    expect(enabledButton(shipping, "Edit Package size")).toBe(true);
    expect(enabledButton(missing, "Fix with Ant")).toBe(true);
    const signedOut = render({ etsy: { state: "not_saved", error: "Reconnect Etsy.", error_code: "signed_out" } }, {}, { selected: "etsy", etsyReady: true });
    expect(enabledButton(signedOut, "Reconnect Etsy")).toBe(true);
    const challenge = render({ mercari: { state: "draft", draft_url: "https://www.mercari.com/sell/draft/x/", error: "Finish Mercari's check.",
      error_code: "challenge" } }, {}, { selected: "mercari" });
    expect(enabledButton(challenge, "Open Mercari")).toBe(true);
    expect(enabledButton(challenge, "Try again…")).toBe(true);
    const later = new Date(Date.now() + 60_000).toISOString();
    const limited = render({ poshmark: { state: "not_saved", error: "Poshmark is busy.", error_code: "rate_limited", retry_after: later } }, {}, { selected: "poshmark" });
    expect(/<button[^>]*disabled=""[^>]*>Retry in \d+s<\/button>/.test(limited)).toBe(true);
  });

  it("hides raw Depop JSON dumps and offers Edit Price and Try update again on a failed live update", () => {
    const rawProduct = JSON.stringify({
      active_status: "active",
      attributes: { condition: "used_good", product_type: "jumpers" },
      brand_id: 655,
      id: 971837666,
      pictures: [{ id: 5049885141 }],
      seller: { id: 439456208, username: "shop" },
      variants_all: [{ id: 19, variant: "XL" }],
    });
    const html = render(
      { depop: { state: "published", revision_id: "current", error: "Depop did not keep the updated price. Check the live listing.",
        error_code: "schema_drift", marketplace_message: rawProduct } },
      { depop: { ...live, url: "https://www.depop.com/products/jacket/", listing_id: "jacket" } },
      { selected: "depop", onEditField: vi.fn(), onAskChat: vi.fn() },
    );
    expect(html).toContain("Depop did not keep the updated price. Check the live listing.");
    expect(html).not.toContain("active_status");
    expect(html).not.toContain("variants_all");
    expect(html).not.toContain("<details");
    expect(enabledButton(html, "Edit Price")).toBe(true);
    expect(enabledButton(html, "Try update again…")).toBe(true);
  });

  it("shows direct recovery actions for unconfirmed, failed delist, and settings errors", () => {
    const unconfirmed = render(
      { depop: { state: "unknown", error: "Anteroom could not confirm what happened.", error_code: "uncertain", verification: "needs_review" } },
      {}, { selected: "depop" },
    );
    expect(enabledButton(unconfirmed, "Check now")).toBe(true);
    expect(enabledButton(unconfirmed, "I checked it myself…")).toBe(true);
    expect(enabledButton(unconfirmed, "Mark as listed…")).toBe(true);

    const failedDelist = render(
      {},
      { mercari: { ...live, state: "failed", error: "Mercari refused the request (HTTP 500).", error_code: "network", verification: "needs_review" } },
      { selected: "mercari" },
    );
    expect(failedDelist).not.toContain("HTTP 500");
    expect(enabledButton(failedDelist, "Check removal")).toBe(true);
    expect(enabledButton(failedDelist, "Try delist again…")).toBe(true);
    expect(enabledButton(failedDelist, "Mark as not listed")).toBe(true);

    const etsySettings = render(
      { etsy: { state: "not_saved", error: "Etsy needs a shipping profile. Choose one in Settings → Connections.", error_code: "missing_fields" } },
      {}, { selected: "etsy", etsyReady: true, onOpenConnections: vi.fn(), onAskChat: vi.fn() },
    );
    expect(enabledButton(etsySettings, "Open Etsy settings")).toBe(true);
    expect(etsySettings).not.toContain(">Fix with Ant</button>");
  });

  it("does not offer listing-field chat for a confirmed Depop account address refusal", () => {
    const message = "Depop has no ship-from address Anteroom can use. Add or choose a default shipping address in Depop (Settings → Shipping), then List again.";
    const html = render({ depop: { state: "draft", error: message, error_code: "rejected" } },
      {}, { selected: "depop", onAskChat: vi.fn(), onEditField: vi.fn() });
    expect(html).toContain("shipping address in Depop");
    expect(enabledButton(html, "Fix with Ant")).toBe(false);
    expect(html).toContain("Open Depop shipping");
    expect(html).not.toContain("Edit Package size");
  });

  it("recovers persisted Depop shipping names through one reachable Package size action without wire jargon", () => {
    const html = render({ depop: { state: "draft", error: "Depop needs shipping.", error_code: "missing_fields",
      marketplace_message: "missing_fields: national_shipping",
      error_fields: ["national_shipping", "national_shipping_cost", "shipping", "shipping_methods", "parcel_size"].map(field => ({ field, message: "Depop needs shipping." })) } },
    {}, { selected: "depop", onEditField: vi.fn() });
    expect(enabledButton(html, "Edit Package size")).toBe(true);
    expect(html.match(/Edit Package size/g)).toHaveLength(1);
    expect(html).not.toContain("Edit National shipping");
    expect(html).toContain("Check Package size here");
    expect(html).toContain("shipping address in Depop");
    expect(html).not.toContain("missing_fields:");
    expect(html).not.toContain("national_shipping");
  });

  it("preserves distinct validation messages for another marketplace's field", () => {
    const prompt = askChatPrompt("mercari", { state: "draft", error_code: "missing_fields", error: "Mercari needs a size.",
      error_fields: [{ field: "size", message: "Choose a size group." }, { field: "size", message: "Choose a size in that group." }] });
    expect(prompt).toContain("Choose a size group.");
    expect(prompt).toContain("Choose a size in that group.");
  });

  it("keeps shipping aliases scoped to Depop and gives chat the reachable field", () => {
    const draft: NativeDraft = { state: "draft", error_code: "missing_fields", error: "Depop needs shipping.",
      error_fields: [{ field: "national_shipping", message: "Depop needs shipping." }] };
    expect(askChatPrompt("depop", draft)).toContain("Fields: depop_specifics.parcelSize");
    expect(askChatPrompt("depop", draft)).toContain("Anteroom cannot edit that account address");
    const html = render({ mercari: draft }, {}, { selected: "mercari", onEditField: vi.fn() });
    expect(enabledButton(html, "Edit Shipping")).toBe(true);
    expect(html).not.toContain("Check Package size here");
  });

  it("keeps Etsy enum jargon out of the UI and offers chat only for what chat can fix", () => {
    const refused = render({ etsy: { state: "not_saved", error: "Etsy needs to know who made this item.", error_code: "missing_fields",
      error_fields: [{ field: "etsy_specifics.who_made", message: "Etsy needs to know who made this item." }],
      marketplace_message: "Invalid value () for enum(i_did, someone_else, collective)" } }, {}, { selected: "etsy", etsyReady: true, onAskChat: vi.fn(), onEditField: vi.fn() });
    expect(refused).not.toContain("enum(");
    expect(refused).not.toContain("i_did");
    expect(enabledButton(refused, "Edit Who made it")).toBe(true);
    expect(enabledButton(refused, "Fix with Ant")).toBe(true);
    for (const error_code of ["network", "signed_out", "rate_limited", "uncertain"] as const) {
      const html = render({ etsy: { state: "not_saved", error: "Etsy is having trouble right now.", error_code } }, {},
        { selected: "etsy", etsyReady: true, onAskChat: vi.fn() });
      expect(html, String(error_code)).not.toContain(">Fix with Ant</button>");
    }
    const prompt = askChatPrompt("etsy", { state: "not_saved", error: "Etsy needs to know who made this item.", error_code: "missing_fields" });
    expect(prompt).toContain("plain words");
  });

  it("says what a reconnect found instead of leaving the last refusal as the answer", () => {
    expect(reconnectText("Mercari", { ok: true, signed_in: true, state: "signed_in", label: "betwixtandbetween" }))
      .toBe("Mercari is connected as betwixtandbetween. Press List… again to list this item.");
    expect(reconnectText("Mercari", { ok: true, signed_in: false, state: "signed_out" }))
      .toContain("Mercari still needs a sign-in");
    expect(reconnectText("Mercari", undefined)).toBeNull();
  });

  it("asks chat to fix the named fields, not to list", () => {
    const prompt = askChatPrompt("ebay", { state: "not_saved", error: "eBay needs Color.", error_code: "missing_fields",
      marketplace_message: "Color is missing.", error_fields: [{ field: "ebay_specifics.category_specifics.Color", message: "eBay needs Color." }] });
    expect(prompt).toContain("on eBay failed. Anteroom said: eBay needs Color.");
    expect(prompt).toContain("eBay said: Color is missing.");
    expect(prompt).toContain("ebay_specifics.category_specifics.Color (eBay needs Color.)");
    expect(prompt).toContain("Do not list it");
    const deleted = askChatPrompt("depop", { state: "draft", error: "Depop refused the request (HTTP 404).",
      marketplace_message: "Could not find draft with id: [hidden]" });
    expect(deleted).toContain("The saved Depop draft was deleted.");
    expect(deleted).not.toContain("Fill or fix those fields");
  });

  it("offers List again on a marketplace the seller delisted, without Update or Delist", () => {
    const deleted = { ...live, state: "deleted" } as const;
    // Items delisted before the record was reset still read published.
    for (const drafts of [{}, { mercari: { state: "published", revision_id: "current", listing_url: live.url } }] as NativeDrafts[]) {
      const html = render(drafts, { mercari: deleted }, { selected: "mercari" });
      expect(row(html, "Mercari")).toContain("Delisted");
      expect(enabledButton(html, "List…")).toBe(true);
      expect(html).not.toContain(">Update…</button>");
    }
  });

  it("shows Update on a live listing only once the listing has changed", () => {
    const sent = (revision_id: string) => ({ mercari: { state: "published", revision_id, listing_url: live.url } }) as NativeDrafts;
    const current = render(sent("current"), { mercari: live }, { selected: "mercari" });
    expect(current).not.toContain(">Update…</button>");
    expect(current).not.toContain("latest edits");
    const changed = render(sent("older"), { mercari: live }, { selected: "mercari" });
    expect(enabledButton(changed, "Update…")).toBe(true);
    expect(changed).toContain("Your latest edits aren&#x27;t on Mercari yet.");
  });

  it("offers Update on a changed live listing on every direct marketplace", () => {
    const listing = (url: string, listingId: string) => ({ ...live, url, listing_id: listingId });
    for (const [selected, entry] of [
      ["ebay", listing("https://www.ebay.com/itm/123456789012", "123456789012")],
      ["etsy", listing("https://www.etsy.com/listing/123456", "123456")],
      ["poshmark", listing("https://poshmark.com/listing/6adc371572e62463d992ffef", "6adc371572e62463d992ffef")],
      ["mercari", live],
      ["depop", listing("https://www.depop.com/products/x/", "x")],
    ] as const) {
      const html = render({ [selected]: { state: "published", revision_id: "older" } } as NativeDrafts, { [selected]: entry }, { selected });
      expect(enabledButton(html, "Update…")).toBe(true);
      expect(html).not.toContain("List…");
    }
  });

  it("shows missing fields as advice without stopping List", () => {
    const gaps = [{ field: "ebay_specifics.category_specifics.Color", message: "eBay needs Color.", blocking: true }];
    const html = render({}, {}, {
      selected: "ebay", onAskChat: vi.fn(), onEditField: vi.fn(),
      preflight: { marketplaces: { ebay: { ready: false, gaps } } },
    });
    expect(html).toContain("eBay needs Color.");
    expect(html).not.toContain("Fix Color");
    expect(enabledButton(html, "Fix with Ant")).toBe(true);
    expect(enabledButton(html, "List…")).toBe(true);
  });

  it("shows a warning and offers Fix with Ant for a value the marketplace will leave empty", () => {
    const gaps = [{ field: "ebay_specifics.category_specifics.Size", message: "Size “Huge” is not one of eBay's choices, so it is left empty.", blocking: false }];
    const html = render({}, {}, {
      selected: "ebay", onAskChat: vi.fn(), onEditField: vi.fn(),
      preflight: { marketplaces: { ebay: { ready: true, gaps } } },
    });
    expect(html).toContain("is not one of eBay");
    expect(html).not.toContain("Fix Size");
    expect(enabledButton(html, "Fix with Ant")).toBe(true);
    expect(enabledButton(html, "List…")).toBe(true);
  });

  it("offers List on eBay from the same rail", () => {
    const html = render({}, {}, { selected: "ebay" });
    expect(row(html, "eBay")).toContain("Not listed");
    expect(enabledButton(html, "List…")).toBe(true);
  });

  it("gives every marketplace its own actions menu, and offers Delist everywhere only for more than one listing", () => {
    const html = render({}, { mercari: live, ebay: { ...live, url: "https://www.ebay.com/itm/1", listing_id: "1", sold_here: true } });
    expect(row(html, "Mercari")).toContain("Listed");
    expect(row(html, "eBay")).toContain("Sold here");
    for (const name of ["eBay", "Etsy", "Poshmark", "Mercari", "Depop"]) expect(row(html, name)).toContain(`aria-label="${name} actions"`);
    expect(withMenus(() => render({}, { mercari: live, ebay: { ...live, url: "https://www.ebay.com/itm/1", listing_id: "1", sold_here: true } }))).not.toContain("Delist everywhere…");
    expect(withMenus(() => render({}, { mercari: live, depop: { ...live, url: "https://www.depop.com/products/x/", listing_id: "x" } }))).toContain("Delist everywhere…");
  });

  it("offers List everywhere for the marketplaces that are ready, and names them", () => {
    const html = render({}, { mercari: live }, { etsyReady: true });
    expect(html).toContain("List everywhere…");
    expect(html).toContain('title="List on eBay, Etsy, Poshmark, Depop"');
    const blocked = render({}, {}, { preflight: { marketplaces: { ebay: { ready: false, gaps: [{ field: "price", message: "eBay needs a price.", blocking: true }] } } } });
    expect(blocked).toContain('title="List on eBay, Etsy, Poshmark, Mercari, Depop"');
    const sold = { poshmark: { ...live, url: "https://poshmark.com/listing/x", listing_id: "x", sold_here: true } };
    expect(render({}, sold)).not.toContain("List everywhere…");
  });

  it("makes List everywhere the toolbar's one primary action and keeps Delist everywhere in the menu, last, behind a divider", () => {
    // Two live listings and three ready marketplaces: both listing-wide actions show.
    menus.open = true;
    const html = render({}, { mercari: live, depop: { ...live, url: "https://www.depop.com/products/x/", listing_id: "x" } }, { etsyReady: true });
    menus.open = false;
    const toolbar = html.slice(html.indexOf('role="toolbar" aria-label="Listing actions"'));
    const buttons = toolbar.slice(0, toolbar.indexOf('aria-label="More listing actions"'));
    const button = (label: string) => toolbar.match(new RegExp(`<button[^>]*>(?:(?!</button>).)*${label}(?:(?!</button>).)*</button>`))?.[0] ?? "";
    expect(button("List everywhere…")).toContain("bg-primary");
    expect(button("List everywhere…")).toContain("data-glass-host");
    expect(buttons.match(/<button[^>]*\bbg-primary\b/g)).toHaveLength(1);
    const menu = toolbar.slice(toolbar.indexOf('aria-label="More listing actions"'));
    const items = [...menu.matchAll(/<div role="menuitem"[^>]*>(?:<svg\b[^>]*>.*?<\/svg>)?([^<]*)<\/div>|<hr\/>/g)].map((match) => match[1] ?? "—");
    expect(items).toEqual(["Mark as sold…", "—", "Delist everywhere…"]);
    expect(html).not.toContain("Record a sale");
  });

  it("offers scheduling only on a draft that isn't live, or one already scheduled", () => {
    const draft = { ready_to_list: false, scheduled_publish_at: null };
    const toolbar = (html: string) => html.slice(html.indexOf('aria-label="Listing actions"'), html.indexOf('aria-label="More listing actions"'));
    expect(toolbar(render({}, {}, { schedule: draft }))).toContain("Schedule…");
    expect(render({}, { mercari: live }, { schedule: draft })).not.toContain("Schedule…");
    expect(render({}, { mercari: { ...live, sold_here: true } }, { schedule: draft })).not.toContain("Schedule…");
    // A schedule already set stays reachable so it can be cancelled.
    expect(toolbar(render({}, { mercari: live }, { schedule: { ready_to_list: true, scheduled_publish_at: "2026-12-01T17:00:00Z" } })))
      .toContain("Scheduled · ");
    // It never sits above the form any more.
    expect(render({}, {}, { schedule: draft })).not.toContain("Ready to list &amp; schedule publish");
    // A draft on hold says so where scheduling starts.
    expect(toolbar(render({}, {}, { schedule: { ...draft, draft_hold_reason: "Needs model photo" } }))).toContain("On hold");
  });

  it("groups each marketplace's bookkeeping under Tracking, after its marketplace actions", () => {
    menus.open = true;
    const html = render({}, { mercari: live });
    menus.open = false;
    const menu = row(html, "Mercari");
    const tracking = menu.slice(menu.indexOf("Tracking"));
    expect(menu.indexOf("Delist…")).toBeLessThan(menu.indexOf("Tracking"));
    for (const label of ["Mark as listed…", "Mark as sold…", "Mark as not listed"]) expect(tracking).toContain(label);
    expect(menu.slice(0, menu.indexOf("Tracking"))).not.toContain("Mark as");
  });

  it("says on every tab not listed yet whether it is ready, or how many fields the server says it needs", () => {
    const html = render({}, { mercari: live }, { preflight: { marketplaces: {
      ebay: { ready: false, gaps: [
        { field: "price", message: "eBay needs a price.", blocking: true },
        { field: "ebay_specifics.category_specifics.Color", message: "Color is required.", blocking: false, required: true, label: "Color" },
        { field: "marketplace_photos.ebay", message: "One photo is left off.", blocking: false },
      ], missing: [
        { field: "price", label: "Price", message: "eBay needs a price." },
        { field: "ebay_specifics.category_specifics.Color", label: "Color", message: "Color is required." },
      ] },
      poshmark: { ready: true, gaps: [{ field: "marketplace_photos.poshmark", message: "One photo is left off.", blocking: false }] },
      depop: { ready: true, gaps: [] },
    } } });
    expect(row(html, "eBay")).toContain("2 to fill");
    expect(row(html, "eBay")).toContain('title="Needs 2 fields: Price, Color"');
    expect(row(html, "Poshmark")).toContain("Ready");
    expect(row(html, "Depop")).toContain("Ready");
    // A live listing keeps its own state; an unchecked one says nothing new.
    expect(row(html, "Mercari")).toContain("Listed");
    expect(row(html, "Mercari")).not.toContain("Ready");
    expect(render({}, {}, { preflightPlaceholder: true, preflight: { marketplaces: { depop: { ready: true, gaps: [] } } } })).not.toContain("Ready");
  });

  it("says which AI assistant started a running action", () => {
    const running = { state: "publishing", running: true, action: "list", progress: { step: "list", label: "Listing", index: 0, total: 1 } };
    expect(rowStatus("poshmark", undefined, { ...running, requested_by: "mcp:Claude" } as NativeDraft, "current", true))
      .toMatchObject({ tone: "busy", label: "Listing…", detail: "Listing… · From Claude (AI assistant)" });
    expect(rowStatus("poshmark", undefined, running as NativeDraft, "current", true)).toMatchObject({ detail: "Listing…" });
  });

  it("describes each marketplace in List everywhere's picker, and only ready ones are picked by Select all ready", () => {
    const idle = rowStatus("ebay", undefined, undefined, "current", true);
    const base = { status: idle, canAct: true, listable: true, retryIn: 0, soldSomewhere: false, check: { ready: true, gaps: [], missing: [] } };
    const ready = listChoice("ebay", base);
    const needs = listChoice("depop", { ...base, check: { ready: false, gaps: [{ field: "size", message: "Size", blocking: true }],
      missing: [{ field: "size", label: "Size", message: "Size" }, { field: "price", label: "Price", message: "Price" }] } });
    const listed = listChoice("mercari", { ...base, status: rowStatus("mercari", live, undefined, "current", true), listable: false });
    const sold = listChoice("poshmark", { ...base, status: rowStatus("poshmark", { ...live, sold_here: true }, undefined, "current", true), listable: false });
    const waiting = listChoice("etsy", { ...base, retryIn: 12 });
    expect(ready).toMatchObject({ label: "Ready", tone: "ready", selectable: true });
    expect(needs).toMatchObject({ label: "Needs 2 fields", tone: "needs", selectable: true });
    expect(needs.missing?.map((item) => item.label)).toEqual(["Size", "Price"]);
    expect(listed).toMatchObject({ label: "Listed", selectable: false });
    expect(sold).toMatchObject({ label: "Sold", selectable: false });
    expect(waiting).toMatchObject({ label: "Retry in 12s", selectable: false });
    expect(listChoice("ebay", { ...base, canAct: false }).selectable).toBe(false);
    expect(listChoice("ebay", { ...base, soldSomewhere: true }).selectable).toBe(false);
    expect(listChoice("ebay", { ...base, check: null })).toMatchObject({ label: "Not checked", selectable: true });
    expect(readyMarketplaces([ready, needs, listed, sold, waiting])).toEqual(["ebay"]);
  });

  it("sets the marketplace where the item sold apart in its own color", () => {
    const sold = { ebay: { ...live, url: "https://www.ebay.com/itm/1", listing_id: "1", sold_here: true }, mercari: live };
    expect(rowStatus("ebay", sold.ebay, undefined, null, true).tone).toBe("sold");
    const html = render({}, sold, { selected: "ebay" });
    expect(row(html, "eBay")).toContain("text-info-foreground");
    expect(row(html, "Mercari")).not.toContain("text-info-foreground");
    expect(html).toMatch(/data-marketplace-pane="ebay" data-tone="sold" class="[^"]*bg-info\/4/);
  });

  it("offers no new listings once the item sold somewhere", () => {
    const sold = { poshmark: { ...live, url: "https://poshmark.com/listing/x", listing_id: "x", sold_here: true } };
    expect(render({}, sold, { selected: "mercari" })).not.toContain("List…");
    expect(render({}, sold, { selected: "depop" })).not.toContain("List…");
  });

  it("shows a failed delist with its reason", () => {
    const html = render({}, { mercari: { ...live, state: "failed", error: "Mercari asked to sign in again." } }, { selected: "mercari" });
    expect(row(html, "Mercari")).toContain("Not delisted");
    expect(html).toContain("Mercari asked to sign in again.");
  });

  it("blocks writes when the saved state could not be loaded or another action runs", () => {
    for (const options of [{ error: new Error("Could not load saved marketplace drafts.") }, { pending: true }]) {
      expect(disabledButton(render({}, {}, { ...options, selected: "mercari" }), "List…")).toBe(true);
      expect(/<button[^>]*disabled=""[^>]*>List(?:ing)?…<\/button>/.test(render({}, {}, { ...options, selected: "poshmark" }))).toBe(true);
    }
  });

  it("shows an eBay draft as saved on eBay without a link", () => {
    const draft = { state: "draft", action: "save_draft", revision_id: "current" } as NativeDraft;
    const saved = rowStatus("ebay", undefined, draft, "current", true);
    expect([saved.label, saved.href, saved.detail]).toEqual(["Saved on eBay", undefined, "Not listed. Buyers cannot see it until you List."]);
    expect(rowStatus("ebay", undefined, draft, "newer", true).detail).toBe("Changes in Anteroom have not been saved to eBay.");
  });

  it("shows Delisted after a delist, Listed while live, and Not listed when never listed", () => {
    expect(rowStatus("ebay", undefined, undefined, "current", true).label).toBe("Not listed");
    expect(rowStatus("mercari", live, undefined, "current", true).label).toBe("Listed");
    expect(rowStatus("ebay", { ...live, state: "deleted" }, undefined, "current", true).label).toBe("Delisted");
    // Delisting clears old errors, so an error after it is from a newer List and must show.
    const refused = rowStatus("poshmark", { ...live, state: "deleted" },
      { state: "draft", error: "Poshmark won't turn on Smart Sell at this Lowest Price.", marketplace_message: "Your minimum price is too low" } as NativeDraft,
      "current", true);
    expect(refused).toMatchObject({ tone: "failed", label: "Not listed", detail: "Poshmark won't turn on Smart Sell at this Lowest Price." });
    expect(refused.said).toBe("Poshmark said: Your minimum price is too low.");
    expect(rowStatus("mercari", { ...live, state: "deleted" }, undefined, "current", true).label).toBe("Delisted");
    expect(rowStatus("depop", { ...live, state: "deleted", url: "https://www.depop.com/products/x/", listing_id: "x" }, undefined, "current", true).label).toBe("Delisted");
    // Already gone says only that the marketplace no longer had it, never who removed it.
    const gone = rowStatus("mercari", { ...live, state: "deleted", already_gone: true, marketplace_message: "Item is no longer available" }, undefined, "current", true);
    expect(gone).toMatchObject({ tone: "neutral", label: "Already gone", detail: "Mercari no longer had this listing when Anteroom went to delist it." });
    expect(gone.said).toBe("Mercari said: Item is no longer available.");

    const upcMessage = '25002: A user error has occurred. UPC has an invalid value of "76705295115". Enter a valid value and try again, or you can leave the UPC field blank. (0=UPC has an invalid value of 76705295115. Enter a valid value and try again, or you can leave the UPC field blank.; 1=UPC has an invalid value of 76705295115. Enter a valid value and try again, or you can leave the UPC field blank.; 2=UPC)';
    const ebayUpc = rowStatus("ebay", undefined,
      { state: "not_saved", error: "eBay did not accept some of this listing's details.", marketplace_message: upcMessage } as NativeDraft,
      "current", true);
    expect(ebayUpc.said).toBe('eBay said: UPC has an invalid value of "76705295115". Enter a valid value and try again, or you can leave the UPC field blank.');
    expect(ebayUpc.said).not.toContain("1=");
    expect(ebayUpc.said).not.toContain("2=UPC");
    expect(withMenus(() => render({}, { depop: { ...live, url: "https://www.depop.com/products/x/", listing_id: "x" } }))).not.toContain("Delist everywhere…");
    expect(withMenus(() => render({}, { mercari: live, depop: { ...live, url: "https://www.depop.com/products/y/", listing_id: "y" } }))).toContain("Delist everywhere…");
    expect(deletable({ ...live, state: "failed" })).toBe(true);
    expect(deletable({ ...live, sold_here: true })).toBe(false);
  });
});

describe("validation summary", () => {
  beforeEach(() => vi.clearAllMocks());

  it("includes both required fields and advisory gaps before the editor has loaded", () => {
    const gaps = [
      { field: "photos", message: "Depop keeps 8 photos. The first 8 of 9 are sent.", blocking: false },
      { field: "depop_specifics.parcelSize", message: "Depop needs a parcel size.", blocking: true },
    ];
    const html = render({}, {}, { selected: "depop", onAskChat: vi.fn(), onEditField: vi.fn(),
      preflight: { marketplaces: { depop: { ready: false, gaps } } } });
    expect(html).toContain('aria-label="Depop validation"');
    expect(html.match(/Depop keeps 8 photos/g)).toHaveLength(1);
    expect(html.match(/Depop needs a parcel size/g)).toHaveLength(1);
  });

  it("keeps Edit <field> reachable when the upper review header has no mounted Fix target for a matching refusal", () => {
    const html = render(
      {
        depop: {
          state: "not_saved",
          error: "Depop needs photos.",
          error_code: "missing_fields",
          error_fields: [{ field: "photos", message: "Depop needs photos." }],
          marketplace_message: "At least one photo is required.",
        },
      },
      {},
      {
        selected: "depop",
        onAskChat: vi.fn(),
        onEditField: vi.fn(),
        preflight: {
          marketplaces: {
            depop: {
              ready: false,
              gaps: [{ field: "photos", message: "Depop needs photos.", blocking: true }],
            },
          },
        },
      },
    );
    expect(enabledButton(html, "Edit Photos")).toBe(true);
  });
});

it("disables only the agent's target row and labels it while other fields stay editable", () => {
  const html = render({}, {}, { selected: "ebay", notes: [], agentLocks: ["ebay_specifics.Size"],
    nativeFields: ["Size", "Color"].map(label => ({ key: `ebay_specifics.${label}`, path: `ebay_specifics.${label}`,
      label, value: "", required: true, options: ["36", "Blue"] })), onAskChat: vi.fn() });
  expect(html).toContain('fieldset disabled="" data-listing-row="ebay_specifics.Size"');
  expect(html).toContain('fieldset data-listing-row="ebay_specifics.Color"');
  expect(html.match(/Ant is editing this field…/g)).toHaveLength(1);
  expect(html).toContain("Fill Color with Ant");
});

describe("field messages in the seller's words", () => {
  beforeEach(() => vi.clearAllMocks());
  type Field = Parameters<typeof render>[2] extends infer O ? O extends { nativeFields?: infer F } ? F : never : never;

  it("offers Reload on a required pick-list whose choices did not load", () => {
    const html = render({}, {}, { selected: "mercari", notes: [], nativeFields: [{ key: "mercari_specifics.brand",
      path: "mercari_specifics.brand", label: "Brand", value: "", required: true, options: [], selection_only: true }] as unknown as Field });
    expect(html).toContain("Mercari&#x27;s choices for this field didn&#x27;t load.");
    expect(html).toMatch(/<button[^>]*aria-label="Reload Brand choices"[^>]*>Reload<\/button>/);
    expect(html).not.toContain("Reopen the listing");
  });

  it("shows Smart Sell as a labelled switch beside Poshmark's price", () => {
    const html = render({}, {}, { selected: "poshmark", notes: [], nativeFields: [
      { key: "poshmark_specifics.poshmarkPrice", path: "poshmark_specifics.poshmarkPrice", label: "Listing Price", value: "40", required: true, options: [] },
      { key: "poshmark_specifics.smartSell.enabled", path: "poshmark_specifics.smartSell.enabled", label: "Smart Sell", value: "true",
        required: false, options: [], input_type: "badge" },
    ] as unknown as Field });
    expect(html).toMatch(/<label[^>]*><span[^>]*role="switch"[^>]*aria-checked="true"/);
    expect(html).toContain("Smart Sell</label>");
    expect(html).not.toMatch(/Smart Sell (ON|OFF)/);
  });
});


describe("Mark as listed prefill", () => {
  const sellerLink = { url: "https://www.depop.com/products/seller-old-157e/", listing_id: "seller-old-157e", source: "seller", sold_here: false } as const;

  it("offers the seller's own live link to correct it", () => {
    expect(markListedPrefill({ ...sellerLink, state: "live" }, false)).toBe(sellerLink.url);
  });

  it("never offers a link Anteroom recorded as deleted", () => {
    expect(markListedPrefill({ ...sellerLink, state: "deleted" }, false)).toBe("");
  });

  it("offers nothing while the last marketplace action is unconfirmed", () => {
    // The seller is about to name the listing that is really there; an old link is one click from replacing it.
    expect(markListedPrefill({ ...sellerLink, state: "live" }, true)).toBe("");
  });

  it("offers nothing for links Anteroom or Vendoo reported", () => {
    expect(markListedPrefill({ ...sellerLink, source: "anteroom", state: "live" }, false)).toBe("");
    expect(markListedPrefill({ ...sellerLink, source: "vendoo", state: "live" }, false)).toBe("");
    expect(markListedPrefill(undefined, false)).toBe("");
  });
});


describe("field re-check after a save", () => {
  it("keeps each row's line, saying Checking… instead of the previous revision's answer", () => {
    const preflight = { marketplaces: { depop: { ready: false, gaps: [
      { field: "depop_specifics.size", message: "Size needs review.", blocking: true },
    ], missing: [{ field: "depop_specifics.size", label: "Size", message: "Size needs review." }] } } };
    expect(row(render({}, {}, { preflight }), "Depop")).toContain("1 to fill");
    const checking = row(render({}, {}, { preflight, preflightPlaceholder: true }), "Depop");
    expect(checking).toContain("Checking…");
    expect(checking).not.toContain("to fill");
    expect(checking).not.toContain("Ready");
  });
});


describe("linking a listing Anteroom delisted", () => {
  const request = { marketplace: "depop" as const, state: "listed" as const, url: "https://www.depop.com/products/seller-old-157e/" };
  const refusal = new ApiRequestError("Anteroom delisted this Depop listing. Paste the link to the listing that is live on Depop now, or confirm it is still there if you just checked.",
    409, false, null, "deleted_listing");

  it("asks the seller, and resends with their confirmation only when they say it is still live", async () => {
    const confirm = vi.fn(async (_message: string, _options: { confirmLabel: string }) => true);
    expect(await relinkAfterDeletedRefusal(refusal, request, confirm)).toEqual({ ...request, relinkDeleted: true });
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(confirm.mock.calls[0]?.[0]).toContain("Anteroom delisted this Depop listing.");
    expect(confirm.mock.calls[0]?.[0]).toContain("Link it anyway only if you just saw it live on Depop.");
  });

  it("does nothing more when the seller cancels", async () => {
    const confirm = vi.fn(async (_message: string, _options: { confirmLabel: string }) => false);
    expect(await relinkAfterDeletedRefusal(refusal, request, confirm)).toBeNull();
    expect(confirm).toHaveBeenCalledTimes(1);
  });

  it("never asks again for a request that already carried the confirmation, or for other refusals", async () => {
    const confirm = vi.fn(async (_message: string, _options: { confirmLabel: string }) => true);
    expect(await relinkAfterDeletedRefusal(refusal, { ...request, relinkDeleted: true }, confirm)).toBeNull();
    expect(await relinkAfterDeletedRefusal(new ApiRequestError("Busy", 409, false, null, "marketplace_busy"), request, confirm)).toBeNull();
    expect(await relinkAfterDeletedRefusal(new Error("Network"), request, confirm)).toBeNull();
    expect(confirm).not.toHaveBeenCalled();
  });
});


describe("a field check that is not running", () => {
  it("never says Checking… for a previous answer kept while the check is off", () => {
    // The query keeps its last answer as a placeholder even when it is disabled
    // (no revision, or no marketplace can act): nothing is being checked then.
    const preflight = { marketplaces: { depop: { ready: false, gaps: [
      { field: "depop_specifics.size", message: "Size needs review.", blocking: true },
    ], missing: [{ field: "depop_specifics.size", label: "Size", message: "Size needs review." }] } } };
    const idle = row(render({}, {}, { preflight, preflightPlaceholder: true, preflightFetching: false }), "Depop");
    expect(idle).not.toContain("Checking…");
    expect(idle).not.toContain("to fill");
  });
});

describe("onboarding connection awareness", () => {
  it("marks disconnected direct and Chrome marketplaces as Not connected with connect actions in listChoice", () => {
    const ebayDisconnected = listChoice("ebay", {
      status: { tone: "idle", label: "Not listed" },
      canAct: true,
      listable: true,
      retryIn: 0,
      soldSomewhere: false,
      check: { ready: true, gaps: [], missing: [] },
      connection: { connected: false, actionLabel: "Connect eBay", targetId: "direct-ebay" },
    });
    expect(ebayDisconnected.label).toBe("Not connected");
    expect(ebayDisconnected.selectable).toBe(false);
    expect(ebayDisconnected.connectAction).toEqual({ label: "Connect eBay", targetId: "direct-ebay" });

    const poshDisconnected = listChoice("poshmark", {
      status: { tone: "idle", label: "Not listed" },
      canAct: true,
      listable: true,
      retryIn: 0,
      soldSomewhere: false,
      check: { ready: true, gaps: [], missing: [] },
      connection: { connected: false, actionLabel: "Connect Anteroom Bridge", targetId: "chrome-bridge" },
    });
    expect(poshDisconnected.label).toBe("Not connected");
    expect(poshDisconnected.selectable).toBe(false);
    expect(poshDisconnected.connectAction).toEqual({ label: "Connect Anteroom Bridge", targetId: "chrome-bridge" });
  });

  it("explains why List is disabled on an unsaved blank draft", () => {
    const html = render({}, {}, { selected: "ebay", revisionId: null });
    expect(html).toContain("Add a photo or title to save this draft first.");
    expect(html).toContain('title="Add a photo or title to save this draft first"');
  });

  it("shows listing history for the selected marketplace on its form", () => {
    const events: MarketplaceHistoryEvent[] = [
      { id: "e-delist", marketplace: "ebay", type: "delisted", at: "2026-12-09T14:00:00+00:00", price: 45 },
      { id: "e-list", marketplace: "ebay", type: "listed", at: "2026-12-01T10:00:00+00:00", price: 45 },
      { id: "p-list", marketplace: "poshmark", type: "listed", at: "2026-12-02T12:00:00+00:00", price: 48 },
    ];
    const ebayHtml = render({}, {}, { selected: "ebay", historyEvents: events });
    expect(ebayHtml).toContain('data-marketplace-history="ebay"');
    expect(ebayHtml).toContain("Delisted");
    expect(ebayHtml).toContain("History (2)");
    expect(ebayHtml).not.toContain('data-marketplace-history="poshmark"');

    const poshHtml = render({}, {}, { selected: "poshmark", historyEvents: events });
    expect(poshHtml).toContain('data-marketplace-history="poshmark"');
    expect(poshHtml).toContain("Listed");
    expect(poshHtml).toContain("$48");
    expect(poshHtml).not.toContain("History (");

    const mercariHtml = render({}, {}, { selected: "mercari", historyEvents: events });
    expect(mercariHtml).not.toContain("data-marketplace-history");
  });
});

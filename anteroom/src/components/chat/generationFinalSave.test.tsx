// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { listingEdits } from "../../api/listingEdits";
import { ApiRequestError } from "../../api/transport";
import type { ConversationActivity, ListingDocument, ListingSaveResult } from "../../api/types";
import { setFormDraftDirty } from "../formDraftGuard";
import { refreshListingQueries } from "./liveChatStore";
import { useChatServerState } from "./useChatServerState";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const CONV = "listing-2688";
let root: Root | null = null;
let client: QueryClient | null = null;

function documentFor(revision: string, listing: Record<string, unknown>): ListingDocument {
  return {
    conversation_id: CONV,
    current_revision_id: revision,
    revision_count: 1,
    listing,
    can_send: false,
    errors: [],
    warnings: [],
    etsy_eligible: false,
  };
}

function activityFor(revision: string, busy = false): ConversationActivity {
  return {
    busy,
    writing: busy,
    items: busy ? ["Preparing marketplace fields…"] : [],
    message_count: 0,
    last_message_id: null,
    listing_revision_id: revision,
  };
}

function saveResult(revision: string, listing: Record<string, unknown>): ListingSaveResult {
  return {
    ok: true,
    revision_id: revision,
    listing,
    etsy_eligible: false,
    validation: { valid: true, can_send: false, errors: [], warnings: [], info: [] },
  };
}

function mountServerState(): QueryClient {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0, gcTime: Infinity } },
  });
  client = queryClient;
  function Harness() {
    useChatServerState(CONV, false);
    return null;
  }
  root = createRoot(document.createElement("div"));
  act(() => {
    root!.render(
      <QueryClientProvider client={queryClient}>
        <Harness />
      </QueryClientProvider>,
    );
  });
  return queryClient;
}

beforeEach(() => {
  vi.spyOn(api.conversations, "messages").mockResolvedValue([]);
  vi.spyOn(api.conversations, "photos").mockResolvedValue([]);
  vi.spyOn(api.jobs, "list").mockResolvedValue([]);
});

afterEach(() => {
  setFormDraftDirty(CONV, "inventory-draft", false);
  if (root) act(() => root!.unmount());
  root = null;
  client?.clear();
  client = null;
  vi.restoreAllMocks();
});

describe("generation's background final save", () => {
  it("refreshes the open listing when the final save finishes before the next activity check", async () => {
    let serverRevision = "ai-rev";
    let serverListing: Record<string, unknown> = { title: "AI title", price: 25 };
    let staleListingReads = 0;
    const listingReads: string[] = [];

    vi.spyOn(api.conversations, "activity").mockImplementation(async () => activityFor(serverRevision));
    vi.spyOn(api.listings, "get").mockImplementation(async () => {
      if (staleListingReads > 0) {
        staleListingReads -= 1;
        listingReads.push("ai-rev");
        return documentFor("ai-rev", { title: "AI title", price: 25 });
      }
      listingReads.push(serverRevision);
      return documentFor(serverRevision, serverListing);
    });
    const update = vi.spyOn(api.listings, "update").mockImplementation(async (_id, listing, expected) => {
      if (expected !== serverRevision) {
        throw new ApiRequestError("This listing changed. Reload it before saving your edits.", 409, false);
      }
      serverRevision = "seller-rev";
      serverListing = listing;
      return saveResult(serverRevision, listing);
    });

    const queryClient = mountServerState();
    await act(async () => {
      await vi.waitFor(() => {
        expect(queryClient.getQueryData<ListingDocument>(["listing", CONV])?.current_revision_id).toBe("ai-rev");
        expect(queryClient.getQueryData<ConversationActivity>(["activity", CONV])?.listing_revision_id).toBe("ai-rev");
      });
    });

    // The stream ends. Its listing refresh still returns the pre-final-save
    // revision, but the next activity check already reports the final save
    // without ever reporting busy.
    staleListingReads = 1;
    serverRevision = "final-rev";
    serverListing = { title: "Final AI title", price: 25 };
    await act(async () => {
      await refreshListingQueries(queryClient, CONV);
    });
    await act(async () => {
      await vi.waitFor(() => {
        expect(queryClient.getQueryData<ListingDocument>(["listing", CONV])?.current_revision_id).toBe("final-rev");
      });
    });
    expect(listingReads).toContain("final-rev");

    const edits = listingEdits(queryClient, CONV);
    await act(async () => {
      edits.save({ title: "Seller title", price: 25 });
      await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    });

    expect(update).toHaveBeenCalledWith(CONV, expect.objectContaining({ title: "Seller title" }), "final-rev");
    expect(edits.getSnapshot()).toEqual({ draft: null, saving: false, error: null });
    expect(queryClient.getQueryData<ListingDocument>(["listing", CONV])?.listing.title).toBe("Seller title");
  });

  it("waits for an unblurred form draft before refreshing the open listing", async () => {
    let serverRevision = "ai-rev";
    let serverListing: Record<string, unknown> = { title: "AI title", price: 25 };
    let staleListingReads = 0;
    const listingReads: string[] = [];
    vi.spyOn(api.conversations, "activity").mockImplementation(async () => activityFor(serverRevision));
    vi.spyOn(api.listings, "get").mockImplementation(async () => {
      if (staleListingReads > 0) {
        staleListingReads -= 1;
        listingReads.push("ai-rev");
        return documentFor("ai-rev", { title: "AI title", price: 25 });
      }
      listingReads.push(serverRevision);
      return documentFor(serverRevision, serverListing);
    });

    const queryClient = mountServerState();
    await act(async () => {
      await vi.waitFor(() => {
        expect(queryClient.getQueryData<ListingDocument>(["listing", CONV])?.current_revision_id).toBe("ai-rev");
        expect(queryClient.getQueryData<ConversationActivity>(["activity", CONV])?.listing_revision_id).toBe("ai-rev");
      });
    });
    await act(async () => { setFormDraftDirty(CONV, "inventory-draft", true); });

    // The final save completes while the seller has an unblurred inventory draft.
    staleListingReads = 1;
    serverRevision = "final-rev";
    serverListing = { title: "Final AI title", price: 25 };
    await act(async () => {
      await refreshListingQueries(queryClient, CONV);
    });
    await act(async () => {
      await vi.waitFor(() => {
        expect(queryClient.getQueryData<ConversationActivity>(["activity", CONV])?.listing_revision_id).toBe("final-rev");
      });
    });
    expect(queryClient.getQueryData<ListingDocument>(["listing", CONV])?.current_revision_id).toBe("ai-rev");

    await act(async () => { setFormDraftDirty(CONV, "inventory-draft", false); });
    await act(async () => {
      await vi.waitFor(() => {
        expect(queryClient.getQueryData<ListingDocument>(["listing", CONV])?.current_revision_id).toBe("final-rev");
      });
    });
    expect(listingReads).toContain("final-rev");
  });

  it("still refuses an edit that conflicts with a save on another device", async () => {
    let serverRevision = "page-rev";
    let serverListing: Record<string, unknown> = { title: "Page title", price: 25 };
    vi.spyOn(api.conversations, "activity").mockImplementation(async () => activityFor(serverRevision));
    vi.spyOn(api.listings, "get").mockImplementation(async () => documentFor(serverRevision, serverListing));
    const update = vi.spyOn(api.listings, "update").mockImplementation(async (_id, listing, expected) => {
      if (expected !== serverRevision) {
        throw new ApiRequestError("This listing changed. Reload it before saving your edits.", 409, false);
      }
      return saveResult("unexpected", listing);
    });

    const queryClient = mountServerState();
    await act(async () => {
      await vi.waitFor(() => {
        expect(queryClient.getQueryData<ListingDocument>(["listing", CONV])?.current_revision_id).toBe("page-rev");
        expect(queryClient.getQueryData<ConversationActivity>(["activity", CONV])?.listing_revision_id).toBe("page-rev");
      });
    });

    // Another device saves before this page's next activity check.
    serverRevision = "other-device-rev";
    serverListing = { title: "Other device title", price: 30 };
    const edits = listingEdits(queryClient, CONV);
    await act(async () => {
      edits.save({ title: "My title", price: 25 });
      await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    });

    expect(update).toHaveBeenCalledWith(CONV, expect.objectContaining({ title: "My title" }), "page-rev");
    expect(edits.getSnapshot().error).toContain("This listing changed");
    expect(edits.getSnapshot().draft?.title).toBe("My title");
    expect(queryClient.getQueryData<ListingDocument>(["listing", CONV])?.listing.title).toBe("Page title");
  });
});

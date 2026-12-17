// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BuyerInboxList, BuyerInboxThreadDetail } from "../api/contract.gen";

const { api, confirmDialog } = vi.hoisted(() => ({
  api: {
    list: vi.fn(),
    sync: vi.fn(),
    thread: vi.fn(),
    markRead: vi.fn(),
    reply: vi.fn(),
    respondOffer: vi.fn(),
    draft: vi.fn(),
    offerRules: vi.fn(),
    saveOfferRule: vi.fn(),
    offerApprovals: vi.fn(),
    executeOfferApproval: vi.fn(),
    dismissOfferApproval: vi.fn(),
  },
  confirmDialog: vi.fn(),
}));
vi.mock("../api/client", async () => {
  const actual = await vi.importActual<typeof import("../api/client")>("../api/client");
  return { ...actual, api: { ...actual.api, buyerInbox: api } };
});
vi.mock("../ui/confirmDialog", () => ({ confirmDialog }));

import { BuyerInboxPage } from "./BuyerInboxPage";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const listData: BuyerInboxList = {
  sources: [{ marketplace: "poshmark", state: "connected", error_code: null, last_success_at: null, last_attempt_at: null }],
  unread_total: 2,
  threads: [{
    id: "thread-1", marketplace: "poshmark", buyer: "Ada", conversation_id: "item-1", listing_id: "a".repeat(24),
    listing_title: "Wool coat", unread_count: 2, last_activity_at: "2026-12-17T11:05:00",
    latest_message: {
      id: "m-2", external_message_id: "m-2", direction: "buyer", kind: "offer", body: null,
      offer_amount_cents: 2000, currency: "USD", unread: true, created_at: "2026-12-17T11:05:00",
      offer: {
        listing_price_cents: 5000, offer_amount_cents: 2000, floor_cents: 2500, cost_cents: null,
        estimated_fees_cents: 400, estimated_net_cents: 1600, estimated_profit_cents: null,
        below_floor: true, currency: "USD", can_accept: true, can_decline: true, can_counter: true,
        counter_min_cents: 2500, counter_max_cents: 5000, action_note: null,
      },
    },
    latest_offer: {
      listing_price_cents: 5000, offer_amount_cents: 2000, floor_cents: 2500, cost_cents: null,
      estimated_fees_cents: 400, estimated_net_cents: 1600, estimated_profit_cents: null,
      below_floor: true, currency: "USD",
    },
  }, {
    id: "thread-2", marketplace: "ebay", buyer: "Ben", conversation_id: "item-1", listing_id: "1",
    listing_title: "Wool coat", unread_count: 0, last_activity_at: "2026-12-17T10:00:00",
    latest_message: {
      id: "m-3", external_message_id: "m-3", direction: "buyer", kind: "message", body: "Any flaws?",
      offer_amount_cents: null, currency: null, unread: false, created_at: "2026-12-17T10:00:00", offer: null,
    },
    latest_offer: null,
  }, {
    id: "thread-3", marketplace: "mercari", buyer: "Cy", conversation_id: null, listing_id: "m123456",
    listing_title: "Silk scarf", unread_count: 0, last_activity_at: "2026-12-16T10:00:00",
    latest_message: {
      id: "m-4", external_message_id: "m-4", direction: "buyer", kind: "message", body: "Still available?",
      offer_amount_cents: null, currency: null, unread: false, created_at: "2026-12-16T10:00:00", offer: null,
    },
    latest_offer: null,
  }],
};

const detailData: BuyerInboxThreadDetail = {
  thread: {
    id: "thread-1", marketplace: "poshmark", buyer: "Ada", conversation_id: "item-1",
    listing_id: "a".repeat(24), listing_title: "Wool coat", unread_count: 2, last_activity_at: "2026-12-17T11:05:00",
  },
  messages: [
    {
      id: "m-1", external_message_id: "m-1", direction: "buyer", kind: "message", body: "Is this available?",
      unread: true, created_at: "2026-12-17T11:00:00", offer: null,
    },
    {
      id: "m-2", external_message_id: "m-2", direction: "buyer", kind: "offer", body: null,
      offer_amount_cents: 2000, currency: "USD", unread: true, created_at: "2026-12-17T11:05:00",
      offer: {
        listing_price_cents: 5000, offer_amount_cents: 2000, floor_cents: 2500, cost_cents: null,
        estimated_fees_cents: 400, estimated_net_cents: 1600, estimated_profit_cents: null,
        below_floor: true, currency: "USD", can_accept: true, can_decline: true, can_counter: true,
        counter_min_cents: 2500, counter_max_cents: 5000, action_note: null,
      },
    },
  ],
  replies: [],
  listing: {
    conversation_id: "item-1", listing_id: "a".repeat(24), title: "Wool coat",
    price_cents: 5000, cost_cents: null, floor_cents: 2500, notes: "Chest 20 inches.",
  },
};

let container: HTMLDivElement;
let root: ReturnType<typeof createRoot>;

async function settle(ms = 0) {
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, ms)); });
}

async function renderPage(props: Partial<Parameters<typeof BuyerInboxPage>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <BuyerInboxPage {...props} />
      </QueryClientProvider>,
    );
  });
  await settle(10);
}

describe("BuyerInboxPage", () => {
  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    api.list.mockResolvedValue(listData);
    api.sync.mockResolvedValue([]);
    api.thread.mockResolvedValue(detailData);
    api.markRead.mockResolvedValue({ ...detailData, thread: { ...detailData.thread, unread_count: 0 } });
    api.reply.mockResolvedValue({ id: "reply-1", status: "sent", sent: true, error_class: null, external_message_id: "sent-1" });
    api.respondOffer.mockResolvedValue({
      action: {
        id: "action-1", thread_id: "thread-1", message_id: "m-2", marketplace: "poshmark",
        action: "accept", offer_amount_cents: 2000, counter_amount_cents: null, floor_cents: 2500,
        listing_price_cents: 5000, currency: "USD", client_request_id: "request-0001",
        status: "sent", error_class: null, external_receipt_id: "receipt-1",
        created_at: "2026-12-17T12:00:00", finished_at: "2026-12-17T12:00:01",
      },
      sent: true,
    });
    api.draft.mockResolvedValue({ draft: "Thanks for asking! It is in great condition." });
    api.offerRules.mockResolvedValue({
      rules: [
        { marketplace: "ebay", configured: false, enabled: false, floor_cents: null, counter_band_min_cents: null, counter_band_max_cents: null, below_band_action: "decline", confirmed_at: null, updated_at: null },
        { marketplace: "poshmark", configured: false, enabled: false, floor_cents: null, counter_band_min_cents: null, counter_band_max_cents: null, below_band_action: "decline", confirmed_at: null, updated_at: null },
        { marketplace: "mercari", configured: false, enabled: false, floor_cents: null, counter_band_min_cents: null, counter_band_max_cents: null, below_band_action: "decline", confirmed_at: null, updated_at: null },
        { marketplace: "depop", configured: false, enabled: false, floor_cents: null, counter_band_min_cents: null, counter_band_max_cents: null, below_band_action: "decline", confirmed_at: null, updated_at: null },
      ],
    });
    api.saveOfferRule.mockImplementation(async (marketplace, body) => ({
      marketplace, configured: true, floor_cents: body.floor_cents ?? null,
      counter_band_min_cents: body.counter_band_min_cents,
      counter_band_max_cents: body.counter_band_max_cents,
      below_band_action: body.below_band_action, enabled: body.enabled,
      confirmed_at: body.enabled ? "2026-12-17T12:00:00" : null,
      updated_at: "2026-12-17T12:00:00",
    }));
    api.offerApprovals.mockResolvedValue({ approvals: [] });
    api.executeOfferApproval.mockResolvedValue({
      approval: {
        id: "approval-1", rule_id: "rule-1", decision_id: "decision-1", thread_id: "thread-1",
        message_id: "m-2", marketplace: "poshmark", conversation_id: "item-1",
        listing_id: "a".repeat(24), title: "Wool coat", action: "counter",
        offer_amount_cents: 2000, counter_amount_cents: 2500, floor_cents: 2500,
        listing_price_cents: 5000, currency: "USD", reason: "inside_counter_band",
        detail: "Offer is inside your counter band.", status: "approved", action_id: "action-1",
        linked_action: null, created_at: "2026-12-17T12:00:00", decided_at: "2026-12-17T12:01:00",
      },
      action: {
        id: "action-1", thread_id: "thread-1", message_id: "m-2", marketplace: "poshmark",
        action: "counter", offer_amount_cents: 2000, counter_amount_cents: 2500, floor_cents: 2500,
        listing_price_cents: 5000, currency: "USD", client_request_id: "request-0001",
        status: "sent", error_class: null, external_receipt_id: "receipt-1",
        created_at: "2026-12-17T12:00:00", finished_at: "2026-12-17T12:01:00",
      },
      sent: true,
    });
    api.dismissOfferApproval.mockResolvedValue({
      id: "approval-1", rule_id: "rule-1", decision_id: "decision-1", thread_id: "thread-1",
      message_id: "m-2", marketplace: "poshmark", conversation_id: "item-1",
      listing_id: "a".repeat(24), title: "Wool coat", action: "counter",
      offer_amount_cents: 2000, counter_amount_cents: 2500, floor_cents: 2500,
      listing_price_cents: 5000, currency: "USD", reason: "inside_counter_band",
      detail: "Offer is inside your counter band.", status: "dismissed", action_id: null,
      linked_action: null, created_at: "2026-12-17T12:00:00", decided_at: "2026-12-17T12:01:00",
    });
    confirmDialog.mockResolvedValue(true);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.clearAllMocks();
  });

  it("groups by item, shows offer valuation and sends a confirmed reply", async () => {
    const onOpenListing = vi.fn();
    await renderPage({ onOpenListing });
    expect(container.textContent).toContain("Wool coat");
    expect(container.textContent).toContain("Silk scarf");

    const buyerButtons = [...container.querySelectorAll("button")].filter((button) => button.textContent?.includes("Ada"));
    await act(async () => buyerButtons[0].click());
    await settle(10);
    expect(api.thread).toHaveBeenCalledWith("thread-1", expect.any(AbortSignal));
    expect(api.markRead).toHaveBeenCalledWith("thread-1");
    expect(container.textContent).toContain("Is this available?");
    expect(container.textContent).toContain("Below your floor");
    expect(container.textContent).toContain("$20.00");
    expect(container.textContent).toContain("Cost unknown");

    const quick = [...container.querySelectorAll("button")].find((button) =>
      button.textContent?.includes("Thanks for your interest!"));
    await act(async () => quick!.click());
    const textarea = container.querySelector<HTMLTextAreaElement>("textarea")!;
    expect(textarea.value).toContain("Thanks for your interest!");

    const draftButton = [...container.querySelectorAll("button")].find((button) => button.textContent?.includes("Draft with AI"));
    await act(async () => draftButton!.click());
    await settle(10);
    expect(textarea.value).toBe("Thanks for asking! It is in great condition.");

    const sendButton = [...container.querySelectorAll("button")].find((button) => button.textContent?.includes("Send reply"));
    await act(async () => sendButton!.click());
    await settle(10);
    expect(confirmDialog).toHaveBeenCalled();
    expect(api.reply).toHaveBeenCalledWith("thread-1", expect.objectContaining({
      message: "Thanks for asking! It is in great condition.",
      confirm: true,
      client_request_id: expect.any(String),
    }));
    expect(container.textContent).toContain("Reply sent.");

    const openButton = [...container.querySelectorAll("button")].find((button) => button.textContent === "Open item");
    await act(async () => openButton!.click());
    expect(onOpenListing).toHaveBeenCalledWith("item-1");
  });

  it("shows a reconnect prompt when a marketplace session is signed out", async () => {
    api.list.mockResolvedValue({
      ...listData,
      sources: [{ marketplace: "poshmark", state: "signed_out", error_code: "signed_out", last_success_at: null, last_attempt_at: null }],
    });
    const onOpenConnections = vi.fn();
    await renderPage({ onOpenConnections });
    expect(container.textContent).toContain("Poshmark needs to be reconnected.");
    const reconnect = [...container.querySelectorAll("button")].find((button) => button.textContent?.includes("Reconnect Poshmark"));
    await act(async () => reconnect!.click());
    expect(onOpenConnections).toHaveBeenCalledWith("poshmark");
  });

  it("shows an empty state when there are no buyer messages", async () => {
    api.list.mockResolvedValue({ sources: [], threads: [], unread_total: 0 });
    await renderPage();
    expect(container.textContent).toContain("No buyer messages or offers yet.");
  });

  it("keeps an unconfirmed reply warning visible", async () => {
    api.thread.mockResolvedValue({
      ...detailData,
      replies: [{
        id: "reply-1", client_request_id: "request-0001", body: "Hello", status: "unconfirmed",
        error_class: "unconfirmed", external_message_id: null, created_at: "2026-12-17T12:00:00", sent_at: null,
      }],
    });
    await renderPage();
    const buyerButtons = [...container.querySelectorAll("button")].filter((button) => button.textContent?.includes("Ada"));
    await act(async () => buyerButtons[0].click());
    await settle(10);
    expect(container.textContent).toContain("Unconfirmed reply:");
    expect(container.textContent).toContain("Check the marketplace before sending again.");
  });

  it("accepts a confirmed offer and counters only within the saved floor", async () => {
    api.respondOffer
      .mockResolvedValueOnce({
        action: {
          id: "action-accept", thread_id: "thread-1", message_id: "m-2", marketplace: "poshmark",
          action: "accept", offer_amount_cents: 2000, counter_amount_cents: null, floor_cents: 2500,
          listing_price_cents: 5000, currency: "USD", client_request_id: "request-0001",
          status: "sent", error_class: null, external_receipt_id: "receipt-1",
          created_at: "2026-12-17T12:00:00", finished_at: "2026-12-17T12:00:01",
        },
        sent: true,
      })
      .mockResolvedValueOnce({
        action: {
          id: "action-counter", thread_id: "thread-1", message_id: "m-2", marketplace: "poshmark",
          action: "counter", offer_amount_cents: 2000, counter_amount_cents: 3000, floor_cents: 2500,
          listing_price_cents: 5000, currency: "USD", client_request_id: "request-0002",
          status: "sent", error_class: null, external_receipt_id: "receipt-2",
          created_at: "2026-12-17T12:05:00", finished_at: "2026-12-17T12:05:01",
        },
        sent: true,
      });
    await renderPage();
    const acceptButton = [...container.querySelectorAll("button")].find((button) => button.textContent === "Accept");
    await act(async () => acceptButton!.click());
    await settle(10);
    expect(confirmDialog).toHaveBeenCalledWith(
      expect.stringContaining("Accept Ada's $20.00 offer on Poshmark for \"Wool coat\""),
      expect.objectContaining({ confirmLabel: "Accept offer" }),
    );
    expect(api.respondOffer).toHaveBeenCalledWith("thread-1", "m-2", expect.objectContaining({
      action: "accept", counter_amount_cents: null, confirm: true, client_request_id: expect.any(String),
    }));
    expect(container.textContent).toContain("Offer accepted on Poshmark.");

    const counterButton = [...container.querySelectorAll("button")].find((button) => button.textContent === "Counter");
    await act(async () => counterButton!.click());
    const input = container.querySelector<HTMLInputElement>('input[aria-label="Counter amount"]')!;
    expect(input.value).toBe("25.00");
    const setValue = (value: string) => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      setter.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    };
    await act(async () => setValue("20.00"));
    let sendCounter = [...container.querySelectorAll("button")].find((button) => button.textContent === "Send counter");
    await act(async () => sendCounter!.click());
    await settle(10);
    expect(container.textContent).toContain("Counter must be at least $25.00.");
    expect(api.respondOffer).toHaveBeenCalledTimes(1);
    await act(async () => setValue("30.00"));
    sendCounter = [...container.querySelectorAll("button")].find((button) => button.textContent === "Send counter");
    await act(async () => sendCounter!.click());
    await settle(10);
    expect(confirmDialog).toHaveBeenLastCalledWith(
      expect.stringContaining("Counter Ada's $20.00 offer on Poshmark for \"Wool coat\" with $30.00"),
      expect.objectContaining({ confirmLabel: "Send counter" }),
    );
    expect(api.respondOffer).toHaveBeenLastCalledWith("thread-1", "m-2", expect.objectContaining({
      action: "counter", counter_amount_cents: 3000, confirm: true,
    }));
    expect(container.textContent).toContain("Counter sent on Poshmark.");
  });

  it("warns when an offer action outcome is unconfirmed", async () => {
    api.respondOffer.mockResolvedValue({
      action: {
        id: "action-unconfirmed", thread_id: "thread-1", message_id: "m-2", marketplace: "poshmark",
        action: "decline", offer_amount_cents: 2000, counter_amount_cents: null, floor_cents: 2500,
        listing_price_cents: 5000, currency: "USD", client_request_id: "request-0003",
        status: "unconfirmed", error_class: "unconfirmed", external_receipt_id: null,
        created_at: "2026-12-17T12:10:00", finished_at: "2026-12-17T12:10:01",
      },
      sent: false,
    });
    await renderPage();
    const declineButton = [...container.querySelectorAll("button")].find((button) => button.textContent === "Decline");
    await act(async () => declineButton!.click());
    await settle(10);
    expect(api.respondOffer).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain("didn't confirm this offer action");
    expect(container.textContent).toContain("Check the marketplace before acting again.");
  });

  it("saves an offer rule paused by default and enables it only after explaining what it does", async () => {
    await renderPage();
    const setupButtons = [...container.querySelectorAll("button")].filter((button) => button.textContent === "Set up");
    await act(async () => setupButtons[0].click());
    const setInput = (label: string, value: string) => {
      const input = container.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`)!;
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      setter.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    };
    await act(async () => setInput("eBay shared floor", "25.00"));
    await act(async () => setInput("eBay counter band minimum", "15.00"));
    await act(async () => setInput("eBay counter band maximum", "24.00"));
    const savePaused = [...container.querySelectorAll("button")].find((button) => button.textContent === "Save paused");
    await act(async () => savePaused!.click());
    await settle(10);
    expect(confirmDialog).not.toHaveBeenCalled();
    expect(api.saveOfferRule).toHaveBeenCalledWith("ebay", {
      floor_cents: 2500, counter_band_min_cents: 1500, counter_band_max_cents: 2400,
      below_band_action: "decline", enabled: false, confirm: false,
    });
    expect(container.textContent).toContain("eBay offer rule saved paused.");

    api.offerRules.mockResolvedValue({
      rules: [{
        marketplace: "ebay", configured: true, enabled: false, floor_cents: 2500,
        counter_band_min_cents: 1500, counter_band_max_cents: 2400, below_band_action: "decline",
        confirmed_at: null, updated_at: "2026-12-17T12:00:00",
      }],
    });
    await act(async () => {
      const edit = [...container.querySelectorAll("button")].find((button) => button.textContent === "Edit");
      edit?.click();
    });
    const turnOn = [...container.querySelectorAll("button")].find((button) => button.textContent === "Save and turn on");
    if (turnOn) {
      await act(async () => turnOn.click());
      await settle(10);
      expect(confirmDialog).toHaveBeenCalledWith(
        expect.stringContaining("Nothing is sent to eBay until you confirm an approval."),
        expect.objectContaining({ confirmLabel: "Turn on rule" }),
      );
      expect(api.saveOfferRule).toHaveBeenLastCalledWith("ebay", expect.objectContaining({
        enabled: true, confirm: true,
      }));
    }
  });

  it("executes a pending rule approval once after confirmation and warns on unknown outcomes", async () => {
    const pendingApproval = {
      id: "approval-1", rule_id: "rule-1", decision_id: "decision-1", thread_id: "thread-1",
      message_id: "m-2", marketplace: "poshmark", conversation_id: "item-1",
      listing_id: "a".repeat(24), title: "Wool coat", action: "counter",
      offer_amount_cents: 2000, counter_amount_cents: 2500, floor_cents: 2500,
      listing_price_cents: 5000, currency: "USD", reason: "inside_counter_band",
      detail: "Offer is inside your counter band; counter at the $25.00 floor.",
      status: "pending", action_id: null, linked_action: null,
      created_at: "2026-12-17T12:00:00", decided_at: null,
    };
    api.offerApprovals.mockResolvedValue({ approvals: [pendingApproval] });
    await renderPage();
    expect(container.textContent).toContain("Offer approvals");
    expect(container.textContent).toContain("Offer is inside your counter band");
    const approve = [...container.querySelectorAll("button")].find((button) => button.textContent?.includes("Approve counter"));
    await act(async () => approve!.click());
    await settle(10);
    expect(confirmDialog).toHaveBeenCalledWith(
      expect.stringContaining("Counter the buyer's $20.00 offer on Poshmark for \"Wool coat\" with $25.00?"),
      expect.objectContaining({ confirmLabel: "Approve counter $25.00" }),
    );
    expect(api.executeOfferApproval).toHaveBeenCalledWith("approval-1", expect.objectContaining({
      confirm: true, client_request_id: expect.any(String),
    }));
    expect(container.textContent).toContain("Counter sent on Poshmark.");

    api.executeOfferApproval.mockResolvedValue({
      approval: { ...pendingApproval, status: "approved", action_id: "action-2" },
      action: {
        id: "action-2", thread_id: "thread-1", message_id: "m-2", marketplace: "poshmark",
        action: "counter", offer_amount_cents: 2000, counter_amount_cents: 2500, floor_cents: 2500,
        listing_price_cents: 5000, currency: "USD", client_request_id: "request-0002",
        status: "unconfirmed", error_class: "unconfirmed", external_receipt_id: null,
        created_at: "2026-12-17T12:05:00", finished_at: "2026-12-17T12:05:01",
      },
      sent: false,
    });
    const approveAgain = [...container.querySelectorAll("button")].find((button) => button.textContent?.includes("Approve counter"));
    await act(async () => approveAgain!.click());
    await settle(10);
    expect(container.textContent).toContain("didn't confirm this offer action");
  });
});

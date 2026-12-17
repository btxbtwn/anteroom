import { test, expect, type Page } from "@playwright/test";

const threads = {
  sources: [
    { marketplace: "poshmark", state: "connected", error_code: null, last_success_at: "2026-12-17T11:10:00", last_attempt_at: "2026-12-17T11:10:00" },
    { marketplace: "mercari", state: "signed_out", error_code: "signed_out", last_success_at: "2026-12-16T09:00:00", last_attempt_at: "2026-12-17T11:10:00" },
  ],
  unread_total: 2,
  threads: [{
    id: "thread-1", marketplace: "poshmark", buyer: "Ada", conversation_id: "item-1",
    listing_id: "a".repeat(24), listing_title: "Wool coat", unread_count: 2,
    last_activity_at: "2026-12-17T11:05:00",
    latest_message: {
      id: "m-2", external_message_id: "m-2", direction: "buyer", kind: "offer", body: null,
      offer_amount_cents: 2000, currency: "USD", unread: true, created_at: "2026-12-17T11:05:00",
      offer: {
        listing_price_cents: 5000, offer_amount_cents: 2000, floor_cents: 2500, cost_cents: 1000,
        estimated_fees_cents: 400, estimated_net_cents: 1600, estimated_profit_cents: 600,
        below_floor: true, currency: "USD",
      },
    },
    latest_offer: {
      listing_price_cents: 5000, offer_amount_cents: 2000, floor_cents: 2500, cost_cents: 1000,
      estimated_fees_cents: 400, estimated_net_cents: 1600, estimated_profit_cents: 600,
      below_floor: true, currency: "USD",
    },
  }, {
    id: "thread-2", marketplace: "poshmark", buyer: "Ben", conversation_id: "item-1",
    listing_id: "a".repeat(24), listing_title: "Wool coat", unread_count: 0,
    last_activity_at: "2026-12-17T10:00:00",
    latest_message: {
      id: "m-3", external_message_id: "m-3", direction: "buyer", kind: "message",
      body: "Any flaws?", offer_amount_cents: null, currency: null, unread: false,
      created_at: "2026-12-17T10:00:00", offer: null,
    },
    latest_offer: null,
  }, {
    id: "thread-3", marketplace: "ebay", buyer: "Cy", conversation_id: null, listing_id: "123456789012",
    listing_title: "Silk scarf", unread_count: 0, last_activity_at: "2026-12-16T10:00:00",
    latest_message: {
      id: "m-4", external_message_id: "m-4", direction: "buyer", kind: "message",
      body: "Is the fringe intact?", offer_amount_cents: null, currency: null, unread: false,
      created_at: "2026-12-16T10:00:00", offer: null,
    },
    latest_offer: null,
  }],
};

const detail = {
  thread: {
    id: "thread-1", marketplace: "poshmark", buyer: "Ada", conversation_id: "item-1",
    listing_id: "a".repeat(24), listing_title: "Wool coat", unread_count: 0,
    last_activity_at: "2026-12-17T11:05:00",
  },
  messages: [{
    id: "m-1", external_message_id: "m-1", direction: "buyer", kind: "message",
    body: "Is this still available?", offer_amount_cents: null, currency: null, unread: false,
    created_at: "2026-12-17T11:00:00", offer: null,
  }, {
    id: "m-2", external_message_id: "m-2", direction: "buyer", kind: "offer", body: null,
    offer_amount_cents: 2000, currency: "USD", unread: false, created_at: "2026-12-17T11:05:00",
    offer: {
      listing_price_cents: 5000, offer_amount_cents: 2000, floor_cents: 2500, cost_cents: 1000,
      estimated_fees_cents: 400, estimated_net_cents: 1600, estimated_profit_cents: 600,
      below_floor: true, currency: "USD", can_accept: true, can_decline: true, can_counter: true,
      counter_min_cents: 2500, counter_max_cents: 5000, action_note: null,
    },
  }],
  replies: [],
  listing: {
    conversation_id: "item-1", listing_id: "a".repeat(24), title: "Wool coat",
    price_cents: 5000, cost_cents: 1000, floor_cents: 2500, notes: "Chest 20 inches.",
  },
};

const offerRules = {
  rules: [
    { marketplace: "ebay", configured: false, enabled: false, floor_cents: null, counter_band_min_cents: null, counter_band_max_cents: null, below_band_action: "decline", confirmed_at: null, updated_at: null },
    { marketplace: "poshmark", configured: true, enabled: true, floor_cents: 2500, counter_band_min_cents: 1500, counter_band_max_cents: 2400, below_band_action: "decline", confirmed_at: "2026-12-17T11:00:00", updated_at: "2026-12-17T11:00:00" },
    { marketplace: "mercari", configured: false, enabled: false, floor_cents: null, counter_band_min_cents: null, counter_band_max_cents: null, below_band_action: "decline", confirmed_at: null, updated_at: null },
    { marketplace: "depop", configured: false, enabled: false, floor_cents: null, counter_band_min_cents: null, counter_band_max_cents: null, below_band_action: "decline", confirmed_at: null, updated_at: null },
  ],
};

const pendingApproval = {
  id: "approval-1", rule_id: "rule-1", decision_id: "decision-1", thread_id: "thread-1",
  message_id: "m-2", marketplace: "poshmark", conversation_id: "item-1",
  listing_id: "a".repeat(24), title: "Wool coat", action: "counter",
  offer_amount_cents: 2000, counter_amount_cents: 2500, floor_cents: 2500,
  listing_price_cents: 5000, currency: "USD", reason: "inside_counter_band",
  detail: "Offer is inside your counter band; counter at the $25.00 floor.",
  status: "pending", action_id: null, linked_action: null,
  created_at: "2026-12-17T11:06:00", decided_at: null,
};

async function mockInbox(page: Page) {
  let pendingApprovals = [pendingApproval];
  await page.route(/\/api\/buyer-inbox(\/.*)?$/, route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/buyer-inbox/sync") return route.fulfill({ json: [] });
    if (path === "/api/buyer-inbox") return route.fulfill({ json: threads });
    if (path === "/api/buyer-inbox/offer-rules") return route.fulfill({ json: offerRules });
    if (path === "/api/buyer-inbox/offer-approvals") {
      return route.fulfill({ json: { approvals: pendingApprovals } });
    }
    if (path.endsWith("/execute")) {
      pendingApprovals = [];
      return route.fulfill({
        json: {
          approval: { ...pendingApproval, status: "approved", action_id: "action-1", decided_at: "2026-12-17T11:10:00" },
          action: {
            id: "action-1", thread_id: "thread-1", message_id: "m-2", marketplace: "poshmark",
            action: "counter", offer_amount_cents: 2000, counter_amount_cents: 2500, floor_cents: 2500,
            listing_price_cents: 5000, currency: "USD", client_request_id: "request-1",
            status: "sent", error_class: null, external_receipt_id: "receipt-1",
            created_at: "2026-12-17T11:10:00", finished_at: "2026-12-17T11:10:01",
          },
          sent: true,
        },
      });
    }
    if (path.endsWith("/reply")) {
      return route.fulfill({ json: { id: "reply-1", status: "sent", sent: true, error_class: null, external_message_id: "sent-1" } });
    }
    if (path.endsWith("/draft")) return route.fulfill({ json: { draft: "Thanks for asking! It is still available." } });
    if (path.endsWith("/read")) return route.fulfill({ json: detail });
    if (path.includes("/threads/thread-1")) return route.fulfill({ json: detail });
    return route.fulfill({ status: 404, json: { detail: "Not found" } });
  });
}

async function signIn(page: Page) {
  await page.goto("/?sign-in");
  await page.getByLabel("Email address").fill("alice@sandbox.test");
  await page.getByLabel("Password").fill("sandbox");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("button", { name: "Account", exact: true })).toBeVisible();
}

async function openInbox(page: Page, phone: boolean) {
  if (phone) {
    await page.getByRole("button", { name: "Open navigation", exact: true }).click();
    await page.getByRole("button", { name: "Buyer inbox", exact: true }).click();
  } else {
    await page.getByRole("button", { name: "Buyer inbox", exact: true }).click();
  }
  await expect(page.getByText("Wool coat").first()).toBeVisible();
}

for (const scheme of ["light", "dark"] as const) {
  test.describe(`${scheme} appearance`, () => {
    test.use({ colorScheme: scheme });

    test("Buyer inbox groups by item, values offers, drafts and sends with confirmation", async ({ page }, info) => {
      test.setTimeout(120_000);
      const phone = info.project.name === "phone";
      if (!phone) await page.setViewportSize({ width: 1440, height: 900 });
      const shot = (name: string) => page.screenshot({ path: `e2e/results/hosted/screens-${name}-${info.project.name}-${scheme}.png` });
      const errors: string[] = [];
      page.on("pageerror", error => errors.push(error.message));
      await mockInbox(page);
      await signIn(page);
      await openInbox(page, phone);
      await expect(page.getByText("Mercari needs to be reconnected.")).toBeVisible();
      await expect(page.getByText("Below your floor").first()).toBeVisible();
      await expect(page.getByText("Offer approvals")).toBeVisible();
      await expect(page.getByRole("button", { name: "Approve counter $25.00", exact: true })).toBeVisible();
      await expect(page.getByText("Offer rules")).toBeVisible();
      await shot("buyer-inbox-list");

      await page.getByRole("button", { name: /^Ada/ }).click();
      await expect(page.getByText("Is this still available?")).toBeVisible();
      await expect(page.getByText("$20.00").first()).toBeVisible();
      await expect(page.getByText("Estimated profit")).toBeVisible();
      await expect(page.getByRole("button", { name: "Accept", exact: true })).toBeVisible();
      await expect(page.getByRole("button", { name: "Decline", exact: true })).toBeVisible();
      await expect(page.getByRole("button", { name: "Counter", exact: true })).toBeVisible();
      await shot("buyer-inbox-thread");

      await page.getByRole("button", { name: /^Thanks for your interest!/ }).click();
      await expect(page.getByLabel("Reply to buyer")).toHaveValue(/Thanks for your interest!/);
      await page.getByRole("button", { name: "Draft with AI", exact: true }).click();
      await expect(page.getByLabel("Reply to buyer")).toHaveValue("Thanks for asking! It is still available.");
      await page.getByRole("button", { name: "Send reply", exact: true }).click();
      await expect(page.getByText(/Send this reply to Ada on Poshmark/)).toBeVisible();
      await page.getByRole("button", { name: "Send reply", exact: true }).last().click();
      await expect(page.getByText("Reply sent.")).toBeVisible();
      await page.getByRole("button", { name: "Approve counter $25.00", exact: true }).click();
      await expect(page.getByText(/Counter the buyer's \$20\.00 offer on Poshmark/)).toBeVisible();
      await page.getByRole("button", { name: "Approve counter $25.00", exact: true }).last().click();
      await expect(page.getByText("Counter sent on Poshmark.")).toBeVisible();
      expect(errors).toEqual([]);
    });
  });
}

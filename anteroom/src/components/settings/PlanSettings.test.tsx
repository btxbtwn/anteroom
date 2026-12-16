// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import type { SubscriptionSummary } from "../../api/types";
import { desktopRuntime, WorkspaceRuntimeProvider, type WorkspaceRuntime } from "../../app/runtime";
import { PlanSettings } from "./PlanSettings";

const RUNTIME: WorkspaceRuntime = {
  ...desktopRuntime,
  hosted: true,
  account: { id: "11111111-1111-1111-1111-111111111111", email: "alice@sandbox.test" },
};

const FREE_FEATURES = {
  core_sync: false,
  growth_automations: false,
  plaid_expenses: false,
  mcp_access: false,
};

const SYNC_FEATURES = {
  core_sync: true,
  growth_automations: false,
  plaid_expenses: false,
  mcp_access: false,
};

const ALL_FEATURES = {
  core_sync: true,
  growth_automations: true,
  plaid_expenses: true,
  mcp_access: true,
};

const PUBLIC_PLANS: SubscriptionSummary["plans"] = [
  {
    id: "free",
    name: "Free",
    tagline: "Try Anteroom with real listings and 25 starter credits",
    monthly_price_cents: 0,
    annual_price_cents: 0,
    monthly_credits: 25,
    credits_one_time: true,
    monthly_listed_items: 10,
    features: FREE_FEATURES,
    recommended: false,
  },
  {
    id: "lister",
    name: "Lister",
    tagline: "Casual resellers with auto-delist and full native forms",
    monthly_price_cents: 1499,
    annual_price_cents: 14990,
    monthly_credits: 50,
    credits_one_time: false,
    monthly_listed_items: null,
    features: SYNC_FEATURES,
    recommended: false,
  },
  {
    id: "starter",
    name: "Growth",
    tagline: "Part-time resellers using AI drafting every week",
    monthly_price_cents: 3499,
    annual_price_cents: 34990,
    monthly_credits: 400,
    credits_one_time: false,
    monthly_listed_items: null,
    features: SYNC_FEATURES,
    recommended: false,
  },
  {
    id: "pro",
    name: "Pro",
    tagline: "Full-time resellers with marketplace automations and P&L",
    monthly_price_cents: 5999,
    annual_price_cents: 59990,
    monthly_credits: 900,
    credits_one_time: false,
    monthly_listed_items: null,
    features: ALL_FEATURES,
    recommended: true,
  },
];

const WEIGHTS = {
  ai_listing: 5,
  photo_cutout: 1,
  photo_studio: 5,
  measurement_read: 4,
  comps_refresh: 2,
  manual_listing: 0,
};

const ZERO_BREAKDOWN = {
  ai_listing: { count: 0, credits: 0 },
  ai_listing_refund: { count: 0, credits: 0 },
  photo_cutout: { count: 0, credits: 0 },
  photo_studio: { count: 0, credits: 0 },
  photo_refund: { count: 0, credits: 0 },
  measurement_read: { count: 0, credits: 0 },
  measurement_refund: { count: 0, credits: 0 },
  comps_refresh: { count: 0, credits: 0 },
  comps_refund: { count: 0, credits: 0 },
};

function renderWithSummary(summary: SubscriptionSummary): string {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(["subscription-plan", RUNTIME.account?.id], summary);
  try {
    return renderToStaticMarkup(
      <WorkspaceRuntimeProvider value={RUNTIME}>
        <QueryClientProvider client={client}>
          <PlanSettings />
        </QueryClientProvider>
      </WorkspaceRuntimeProvider>,
    );
  } finally {
    client.clear();
  }
}

it("shows one-time starter Smart Credits, Free item cap, credit rates, and available tiers", () => {
  const html = renderWithSummary({
    plan: {
      id: "free",
      name: "Free",
      tagline: "Try Anteroom with real listings and 25 starter credits",
      monthly_price_cents: 0,
      annual_price_cents: 0,
      monthly_credits: 25,
      credits_one_time: true,
      monthly_listed_items: 10,
      features: FREE_FEATURES,
      billing_interval: "monthly",
      unlimited: false,
    },
    period: "2026-11",
    resets_at: "2026-12-01T00:00:00Z",
    limits_enforced: false,
    credits: {
      used: 18,
      limit: 25,
      remaining: 7,
      one_time: true,
      breakdown: {
        ...ZERO_BREAKDOWN,
        ai_listing: { count: 2, credits: 10 },
        photo_cutout: { count: 2, credits: 2 },
        measurement_read: { count: 1, credits: 4 },
        comps_refresh: { count: 1, credits: 2 },
      },
    },
    listed_items: { used: 3, limit: 10, remaining: 7 },
    credit_weights: WEIGHTS,
    plans: PUBLIC_PLANS,
  });

  expect(html).toContain("Plan &amp; Smart Credits");
  expect(html).toContain("Usage is tracked for preview.");
  expect(html).toContain("One-time starter allowance");
  expect(html).toContain("18 / 25");
  expect(html).toContain("3 / 10");
  expect(html).toContain("2 AI listings (10 cr)");
  expect(html).toContain("2 background cuts (2 cr)");
  expect(html).toContain("1 measurement read (4 cr)");
  expect(html).toContain("1 comps refresh (2 cr)");
  expect(html).toContain("Measurement read 4 credits");
  expect(html).toContain("Comps refresh 2 credits");
  expect(html).toContain("$14.99/mo");
  expect(html).toContain("$59.99/mo");
  expect(html).toContain("10 items listed/mo");
  expect(html).toContain("Unlimited items listed · 50 Smart Credits/mo");
  expect(html).toContain("Unlimited items listed · 400 Smart Credits/mo");
  expect(html).toContain("Automations, Plaid &amp; MCP");
  expect(html).toContain("Current");
  expect(html).toContain("Self-serve plan upgrades aren’t open yet; plan limits stay off until upgrades are available.");
});

it.each([false, true])("explains Free thresholds with enforcement set to %s", (limitsEnforced) => {
  const html = renderWithSummary({
    plan: {
      id: "free",
      name: "Free",
      tagline: "Try Anteroom with real listings and 25 starter credits",
      monthly_price_cents: 0,
      annual_price_cents: 0,
      monthly_credits: 25,
      credits_one_time: true,
      monthly_listed_items: 10,
      features: FREE_FEATURES,
      billing_interval: "monthly",
      unlimited: false,
    },
    period: "2026-11",
    resets_at: "2026-12-01T00:00:00Z",
    limits_enforced: limitsEnforced,
    credits: {
      used: 35,
      limit: 25,
      remaining: 0,
      one_time: true,
      breakdown: {
        ...ZERO_BREAKDOWN,
        ai_listing: { count: 7, credits: 35 },
      },
    },
    listed_items: { used: 14, limit: 10, remaining: 0 },
    credit_weights: WEIGHTS,
    plans: PUBLIC_PLANS,
  });

  expect(html).toContain("35 / 25");
  expect(html).toContain("14 / 10");
  if (limitsEnforced) {
    expect(html).toContain("Starter Smart Credits are used up.");
    expect(html).toContain("10-item Free limit. Paid plans include unlimited listings.");
  } else {
    expect(html).toContain("Caps aren’t enforced yet, so AI drafting and AI Studio continue working.");
    expect(html).toContain("Listing caps aren’t enforced yet, so manual, bulk, and cross-listing continue working.");
    expect(html).not.toContain("Starter Smart Credits are used up.");
    expect(html).not.toContain("bg-destructive");
  }
});

it("counts a refunded AI listing generation in the usage summary", () => {
  const html = renderWithSummary({
    plan: {
      id: "free",
      name: "Free",
      tagline: "Try Anteroom with real listings and 25 starter credits",
      monthly_price_cents: 0,
      annual_price_cents: 0,
      monthly_credits: 25,
      credits_one_time: true,
      monthly_listed_items: 10,
      features: FREE_FEATURES,
      billing_interval: "monthly",
      unlimited: false,
    },
    period: "2026-11",
    resets_at: "2026-12-01T00:00:00Z",
    limits_enforced: false,
    credits: {
      used: 0,
      limit: 25,
      remaining: 25,
      one_time: true,
      breakdown: {
        ...ZERO_BREAKDOWN,
        ai_listing: { count: 1, credits: 5 },
        ai_listing_refund: { count: 1, credits: -5 },
      },
    },
    listed_items: { used: 1, limit: 10, remaining: 9 },
    credit_weights: WEIGHTS,
    plans: PUBLIC_PLANS,
  });

  expect(html).toContain("1 AI listing (5 cr)");
  expect(html).toContain("1 refunded (-5 cr)");
  expect(html).toContain("0 / 25");
});

it("shows unlimited items when a paid plan runs out of Smart Credits", () => {
  const html = renderWithSummary({
    plan: {
      id: "lister",
      name: "Lister",
      tagline: "Casual resellers with auto-delist and full native forms",
      monthly_price_cents: 1499,
      annual_price_cents: 14990,
      monthly_credits: 50,
      credits_one_time: false,
      monthly_listed_items: null,
      features: SYNC_FEATURES,
      billing_interval: "monthly",
      unlimited: false,
    },
    period: "2026-11",
    resets_at: "2026-12-01T00:00:00Z",
    limits_enforced: true,
    credits: {
      used: 50,
      limit: 50,
      remaining: 0,
      one_time: false,
      breakdown: {
        ...ZERO_BREAKDOWN,
        ai_listing: { count: 10, credits: 50 },
      },
    },
    listed_items: { used: 351, limit: null, remaining: null },
    credit_weights: WEIGHTS,
    plans: PUBLIC_PLANS,
  });

  expect(html).toContain("Resets Dec 1, 2026 (UTC)");
  expect(html).toContain("Monthly Smart Credits are used up.");
  expect(html).toContain("351 · Unlimited");
  expect(html).not.toContain("item Lister limit");
  expect(html).not.toContain("Usage is tracked for preview.");
});

it("renders Unmetered status for internal Unlimited accounts without cap preview notice", () => {
  const html = renderWithSummary({
    plan: {
      id: "unlimited",
      name: "Unlimited",
      tagline: "Unmetered internal account",
      monthly_price_cents: 0,
      annual_price_cents: 0,
      monthly_credits: null,
      credits_one_time: false,
      monthly_listed_items: null,
      features: ALL_FEATURES,
      billing_interval: "monthly",
      unlimited: true,
    },
    period: "2026-11",
    resets_at: "2026-12-01T00:00:00Z",
    limits_enforced: false,
    credits: {
      used: 240,
      limit: null,
      remaining: null,
      one_time: false,
      breakdown: {
        ...ZERO_BREAKDOWN,
        ai_listing: { count: 48, credits: 240 },
      },
    },
    listed_items: { used: 42, limit: null, remaining: null },
    credit_weights: WEIGHTS,
    plans: PUBLIC_PLANS,
  });

  expect(html).toContain("Unmetered");
  expect(html).toContain("240 used · Unlimited");
  expect(html).toContain("42 · Unlimited");
  expect(html).not.toContain("Usage is tracked for preview.");
});

const PAID_TERMS: NonNullable<SubscriptionSummary["billing_terms"]> = {
  billing_enabled: false,
  price_summary: "$14.99 per month",
  trial_days: 0,
  trial_summary: "Paid plans have no free trial. You aren’t charged for your current plan while billing is off.",
  next_renewal_at: null,
  renewal_summary:
    "Billing isn’t open yet, so there’s no payment method on file and nothing will renew or be charged.",
  refund_summary:
    "No plan charges are being taken, so there is nothing to refund. Failed AI and photo calls return their Smart Credits automatically.",
  cancellation_summary:
    "Plans are managed by the Anteroom team right now. Cancel in one step by emailing support@myanteroom.com from your account email; we’ll move you to the Free plan. No plan charge applies while billing is off.",
  cancellation_self_serve: false,
  cancellation_support_email: "support@myanteroom.com",
};

it("shows plan price, trial, next renewal, refund terms and one-step cancellation before any checkout", () => {
  const html = renderWithSummary({
    plan: {
      id: "lister",
      name: "Lister",
      tagline: "Casual resellers with auto-delist and full native forms",
      monthly_price_cents: 1499,
      annual_price_cents: 14990,
      monthly_credits: 50,
      credits_one_time: false,
      monthly_listed_items: null,
      features: SYNC_FEATURES,
      billing_interval: "monthly",
      unlimited: false,
    },
    period: "2026-11",
    resets_at: "2026-12-01T00:00:00Z",
    limits_enforced: false,
    credits: {
      used: 12,
      limit: 50,
      remaining: 38,
      one_time: false,
      breakdown: {
        ...ZERO_BREAKDOWN,
        ai_listing: { count: 2, credits: 10 },
        comps_refresh: { count: 1, credits: 2 },
      },
    },
    listed_items: { used: 7, limit: null, remaining: null },
    credit_weights: WEIGHTS,
    plans: PUBLIC_PLANS,
    billing_terms: PAID_TERMS,
  });

  expect(html).toContain("Plan terms");
  expect(html).toContain("Price");
  expect(html).toContain("$14.99 per month");
  expect(html).toContain("Billing isn’t open yet. No payment method is on file and you won’t be charged for your plan.");
  expect(html).toContain("Trial");
  expect(html).toContain("No free trial");
  expect(html).toContain("Paid plans have no free trial. You aren’t charged for your current plan while billing is off.");
  expect(html).toContain("Next renewal");
  expect(html).toContain("Not scheduled");
  expect(html).toContain(
    "Billing isn’t open yet, so there’s no payment method on file and nothing will renew or be charged.",
  );
  expect(html).toContain("Refund terms");
  expect(html).toContain("No plan charges are being taken, so there is nothing to refund.");
  expect(html).toContain("Failed AI and photo calls return their Smart Credits automatically.");
  expect(html).toContain("Cancel plan");
  expect(html).toContain("Cancel in one step");
  expect(html).toContain("support@myanteroom.com");
  expect(html).toContain("mailto:support@myanteroom.com?subject=Cancel%20my%20Anteroom%20plan");
  expect(html).toContain("alice%40sandbox.test");
});

it("shows the annual price and next renewal date when billing supplies one", () => {
  const html = renderWithSummary({
    plan: {
      id: "lister",
      name: "Lister",
      tagline: "Casual resellers with auto-delist and full native forms",
      monthly_price_cents: 1499,
      annual_price_cents: 14990,
      monthly_credits: 50,
      credits_one_time: false,
      monthly_listed_items: null,
      features: SYNC_FEATURES,
      billing_interval: "annual",
      unlimited: false,
    },
    period: "2026-11",
    resets_at: "2026-12-01T00:00:00Z",
    limits_enforced: true,
    credits: {
      used: 0,
      limit: 50,
      remaining: 50,
      one_time: false,
      breakdown: ZERO_BREAKDOWN,
    },
    listed_items: { used: 0, limit: null, remaining: null },
    credit_weights: WEIGHTS,
    plans: PUBLIC_PLANS,
    billing_terms: {
      ...PAID_TERMS,
      billing_enabled: true,
      price_summary: "$149.90 per year ($12.49 per month)",
      next_renewal_at: "2026-12-01T00:00:00Z",
    },
  });

  expect(html).toContain("$149.90 per year ($12.49 per month)");
  expect(html).toContain("The price for your current plan.");
  expect(html).toContain("Dec 1, 2026");
});

it("shows Free terms without a Cancel plan button", () => {
  const html = renderWithSummary({
    plan: {
      id: "free",
      name: "Free",
      tagline: "Try Anteroom with real listings and 25 starter credits",
      monthly_price_cents: 0,
      annual_price_cents: 0,
      monthly_credits: 25,
      credits_one_time: true,
      monthly_listed_items: 10,
      features: FREE_FEATURES,
      billing_interval: "monthly",
      unlimited: false,
    },
    period: "2026-11",
    resets_at: "2026-12-01T00:00:00Z",
    limits_enforced: false,
    credits: {
      used: 0,
      limit: 25,
      remaining: 25,
      one_time: true,
      breakdown: ZERO_BREAKDOWN,
    },
    listed_items: { used: 0, limit: 10, remaining: 10 },
    credit_weights: WEIGHTS,
    plans: PUBLIC_PLANS,
    billing_terms: {
      ...PAID_TERMS,
      price_summary: "Free — $0",
      trial_summary: "The Free plan is free for as long as you use it.",
      renewal_summary: "The Free plan has no charge and doesn’t renew.",
      cancellation_summary: "You’re on the Free plan. There’s nothing to cancel.",
    },
  });

  expect(html).toContain("Free — $0");
  expect(html).toContain("You’re on the Free plan. There’s nothing to cancel.");
  expect(html).not.toContain("Cancel plan");
});

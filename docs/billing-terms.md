# Plan terms before checkout

Billing is a trust decision, not a checkout detail. Every plan screen must show
the price, trial length, next renewal date, refund terms and cancellation path
in plain language before a seller can pay, and cancelling must take one step
from Settings.

Today Anteroom has no self-serve checkout, no billing provider, no
self-serve cancellation endpoint, and plan caps are off
(`PLAN_LIMITS_ENFORCED = False` in
`anteroom/server/anteroom/services/subscriptions.py`). Operator plan
assignments already exist, so the web and iPhone plan screens still need honest
terms now rather than waiting for checkout.

## Where the terms live

- **Source of truth:** `billing_terms()` in
  `anteroom/server/anteroom/services/subscriptions.py` returns the terms in
  `GET /api/settings/subscription`.
- **Shared contract:** `SubscriptionBillingTerms` and `SubscriptionSummary` in
  `anteroom/server/anteroom/routes/api_contract.py`, regenerated into the web
  and iPhone models with `python anteroom/scripts/api-contract.py`.
- **Web:** Settings → Usage → Plan & Smart Credits (`PlanSettings.tsx`) renders
  the `Plan terms` section and the one-step cancel link.
- **iPhone:** Settings → Account → Plan & usage
  (`PlanSettingsView.swift` and `PlanSettingsPresentation` in
  `PlanSettingsModels.swift`) renders the same section and link.

Bringing the terms from the API keeps the two surfaces from drifting and lets a
test pin the exact seller-facing wording.

## Current terms (billing off)

These are intentionally neutral because no payment exists yet:

- **Billing:** off. No payment method is on file and no plan charge is taken.
- **Price:** the public plan definition's price, monthly or annual. Free is
  `Free — $0`; paid plans show their monthly price or annual price with the
  monthly equivalent (for example `$149.90 per year ($12.49 per month)`);
  internal Unlimited accounts are `Unmetered — not billed`.
- **Trial:** 0 days, shown as `No free trial`. The Free plan is free for as long
  as the seller uses it; paid plans have no free trial.
- **Next renewal:** `next_renewal_at` is `None`, shown as `Not scheduled`, with
  copy explaining that billing is off, no payment method is on file, and
  nothing will renew or be charged. This is not the Smart Credit usage reset
  date, which is shown separately.
- **Refund terms:** no plan charges are being taken, so there is nothing to
  refund. Failed AI and photo calls automatically return their Smart Credits.
- **Cancellation:** one step from the plan screen opens an email to
  `support@myanteroom.com` with the subject `Cancel my Anteroom plan`. Plans are
  managed by the Anteroom team right now, so support moves the account to Free;
  no plan charge applies while billing is off. The API sets
  `cancellation_self_serve = false` because no self-serve cancel route exists.
  Do not present a fake cancel endpoint or invent a billing-provider portal.

## Before checkout ships or `PLAN_LIMITS_ENFORCED` turns on

Do not flip `BILLING_ENABLED` or `PLAN_LIMITS_ENFORCED` until all of these land
in the same approved release:

1. A real checkout and billing path from Settings, with the same terms shown
   before the seller confirms payment.
2. Real values in `billing_terms()`: actual charged price, trial length (0 if
   none), the billing provider's actual UTC `next_renewal_at`, plan refund terms
   that match the public Terms of Service, and the real cancellation path
   (self-serve one-step cancel, or the still-current support path).
3. Updated seller-facing terms in the web PlanSettings test, the iPhone
   `PlanSettingsTests` model test, and the server subscription tests.
4. If self-serve cancellation ships, update the server and both clients so one
   step from Settings cancels without a retention maze, and set
   `cancellation_self_serve = true`.

Never promise a trial, renewal date, charge or refund that the billing system
cannot perform. If a term is not configured, say so plainly instead of
inventing a date or price.

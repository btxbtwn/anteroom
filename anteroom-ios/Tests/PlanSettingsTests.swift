import Foundation

private var failures = 0
private func check(_ condition: Bool, _ message: String) {
    if !condition {
        fputs("FAIL: \(message)\n", stderr)
        failures += 1
    }
}

private func decode(_ json: String) -> SubscriptionSummary {
    try! JSONDecoder().decode(SubscriptionSummary.self, from: Data(json.utf8))
}

private func paidJSON(
    nextRenewalAt: String = "null",
    trialDays: Int = 0,
    annual: Bool = true
) -> String {
    let interval = annual ? "annual" : "monthly"
    return """
    {
      "plan": {
        "id": "lister", "name": "Lister",
        "tagline": "Casual resellers with auto-delist and full native forms",
        "monthly_price_cents": 1499, "annual_price_cents": 14990,
        "monthly_credits": 50, "credits_one_time": false,
        "monthly_listed_items": null,
        "features": {"core_sync": true, "growth_automations": false, "plaid_expenses": false, "mcp_access": false},
        "billing_interval": "\(interval)", "unlimited": false
      },
      "period": "2026-11", "resets_at": "2026-12-01T00:00:00Z", "limits_enforced": false,
      "credits": {
        "used": 12, "limit": 50, "remaining": 38, "one_time": false,
        "breakdown": {
          "ai_listing": {"count": 2, "credits": 10},
          "ai_listing_refund": {"count": 0, "credits": 0},
          "photo_cutout": {"count": 1, "credits": 1},
          "photo_studio": {"count": 0, "credits": 0},
          "photo_refund": {"count": 0, "credits": 0},
          "measurement_read": {"count": 0, "credits": 0},
          "measurement_refund": {"count": 0, "credits": 0},
          "comps_refresh": {"count": 1, "credits": 2},
          "comps_refund": {"count": 1, "credits": -1}
        }
      },
      "listed_items": {"used": 7, "limit": null, "remaining": null},
      "credit_weights": {
        "ai_listing": 5, "photo_cutout": 1, "photo_studio": 5,
        "measurement_read": 4, "comps_refresh": 2, "manual_listing": 0
      },
      "plans": [
        {
          "id": "free", "name": "Free",
          "tagline": "Try Anteroom with real listings and 25 starter credits",
          "monthly_price_cents": 0, "annual_price_cents": 0,
          "monthly_credits": 25, "credits_one_time": true, "monthly_listed_items": 10,
          "features": {"core_sync": false, "growth_automations": false, "plaid_expenses": false, "mcp_access": false},
          "recommended": false
        },
        {
          "id": "lister", "name": "Lister",
          "tagline": "Casual resellers with auto-delist and full native forms",
          "monthly_price_cents": 1499, "annual_price_cents": 14990,
          "monthly_credits": 50, "credits_one_time": false, "monthly_listed_items": null,
          "features": {"core_sync": true, "growth_automations": false, "plaid_expenses": false, "mcp_access": false},
          "recommended": false
        }
      ],
      "billing_terms": {
        "billing_enabled": false,
        "price_summary": "$149.90 per year ($12.49 per month)",
        "trial_days": \(trialDays),
        "trial_summary": "Paid plans have no free trial. You aren’t charged for your current plan while billing is off.",
        "next_renewal_at": \(nextRenewalAt),
        "renewal_summary": "Billing isn’t open yet, so there’s no payment method on file and nothing will renew or be charged.",
        "refund_summary": "No plan charges are being taken, so there is nothing to refund. Failed AI and photo calls return their Smart Credits automatically.",
        "cancellation_summary": "Plans are managed by the Anteroom team right now. Cancel in one step by emailing support@myanteroom.com from your account email; we’ll move you to the Free plan. No plan charge applies while billing is off.",
        "cancellation_self_serve": false,
        "cancellation_support_email": "support@myanteroom.com"
      }
    }
    """
}

private let freeJSON = """
{
  "plan": {
    "id": "free", "name": "Free",
    "tagline": "Try Anteroom with real listings and 25 starter credits",
    "monthly_price_cents": 0, "annual_price_cents": 0,
    "monthly_credits": 25, "credits_one_time": true, "monthly_listed_items": 10,
    "features": {"core_sync": false, "growth_automations": false, "plaid_expenses": false, "mcp_access": false},
    "billing_interval": "monthly", "unlimited": false
  },
  "period": "2026-11", "resets_at": "2026-12-01T00:00:00Z", "limits_enforced": false,
  "credits": {
    "used": 0, "limit": 25, "remaining": 25, "one_time": true,
    "breakdown": {
      "ai_listing": {"count": 0, "credits": 0}, "ai_listing_refund": {"count": 0, "credits": 0},
      "photo_cutout": {"count": 0, "credits": 0}, "photo_studio": {"count": 0, "credits": 0},
      "photo_refund": {"count": 0, "credits": 0}, "measurement_read": {"count": 0, "credits": 0},
      "measurement_refund": {"count": 0, "credits": 0}, "comps_refresh": {"count": 0, "credits": 0},
      "comps_refund": {"count": 0, "credits": 0}
    }
  },
  "listed_items": {"used": 0, "limit": 10, "remaining": 10},
  "credit_weights": {
    "ai_listing": 5, "photo_cutout": 1, "photo_studio": 5,
    "measurement_read": 4, "comps_refresh": 2, "manual_listing": 0
  },
  "plans": [],
  "billing_terms": {
    "billing_enabled": false,
    "price_summary": "Free — $0",
    "trial_days": 0,
    "trial_summary": "The Free plan is free for as long as you use it.",
    "next_renewal_at": null,
    "renewal_summary": "The Free plan has no charge and doesn’t renew.",
    "refund_summary": "No plan charges are being taken, so there is nothing to refund. Failed AI and photo calls return their Smart Credits automatically.",
    "cancellation_summary": "You’re on the Free plan. There’s nothing to cancel.",
    "cancellation_self_serve": false,
    "cancellation_support_email": "support@myanteroom.com"
  }
}
"""

@main
struct PlanSettingsTests {
    static func main() {
        let paid = PlanSettingsPresentation(decode(paidJSON()))
        check(paid.planName == "Lister", "current plan name")
        check(paid.planPrice == "$149.90/yr", "current plan price for annual billing")
        check(paid.creditsLabel == "12 / 50", "Smart Credit usage")
        check(paid.creditsDetail == "Resets Dec 1, 2026 (UTC)", "Smart Credit reset date")
        check(paid.breakdown == "2 AI listings (10 cr) · 1 background cut (1 cr) · 1 comps refresh (2 cr) · 1 refunded (-1 cr)",
              "Smart Credit breakdown, including refunds")
        check(paid.listedItemsLabel == "7 · Unlimited", "listed items usage")
        check(paid.previewNote?.contains("Usage is tracked for preview.") == true, "limits-off preview note")

        let terms = paid.terms
        check(terms?.billingEnabled == false, "billing is off")
        check(terms?.price == "$149.90 per year ($12.49 per month)", "price term")
        check(terms?.trialLabel == "No free trial", "trial length")
        check(terms?.trialSummary.contains("Paid plans have no free trial.") == true, "trial summary")
        check(terms?.renewalDate == "Not scheduled", "next renewal is not scheduled while billing is off")
        check(terms?.renewalSummary.contains("no payment method on file") == true, "renewal summary")
        check(terms?.refundSummary.contains("nothing to refund") == true, "refund terms")
        check(terms?.refundSummary.contains("Smart Credits automatically") == true, "Smart Credit refunds")
        check(terms?.cancellationSummary.contains("Cancel in one step") == true, "one-step cancellation term")
        check(terms?.cancellationSummary.contains("support@myanteroom.com") == true, "cancellation support email")
        check(terms?.canCancel == true, "paid plan offers cancel")
        let cancelURL = terms?.cancellationURL
        let cancelComponents = cancelURL.flatMap { URLComponents(url: $0, resolvingAgainstBaseURL: false) }
        check(cancelURL?.scheme == "mailto", "cancel opens an email")
        check(cancelURL?.path == "support@myanteroom.com", "cancel emails support")
        check(cancelComponents?.queryItems?.first(where: { $0.name == "subject" })?.value == "Cancel my Anteroom plan",
              "cancel prefills the subject")
        let withEmail = PlanSettingsPresentation(decode(paidJSON()), accountEmail: "alice@sandbox.test")
        let body = withEmail.terms?.cancellationURL
            .flatMap { URLComponents(url: $0, resolvingAgainstBaseURL: false) }?
            .queryItems?.first(where: { $0.name == "body" })?.value
        check(body == "Please cancel the paid Anteroom plan for alice@sandbox.test and move me to the Free plan.",
              "cancel prefills the account email")

        let monthly = PlanSettingsPresentation(decode(paidJSON(annual: false)))
        check(monthly.planPrice == "$14.99/mo", "monthly current plan price")

        let scheduled = PlanSettingsPresentation(decode(paidJSON(nextRenewalAt: "\"2026-12-01T00:00:00Z\"")))
        check(scheduled.terms?.renewalDate == "Dec 1, 2026", "next renewal date when billing gives one")

        let free = PlanSettingsPresentation(decode(freeJSON))
        check(free.planPrice == "Free", "Free plan price")
        check(free.terms?.price == "Free — $0", "Free price term")
        check(free.terms?.trialLabel == "No free trial", "Free plan has no trial")
        check(free.terms?.renewalDate == "Not scheduled", "Free plan has no renewal")
        check(free.terms?.canCancel == false && free.terms?.cancellationURL == nil, "Free plan has no cancel action")
        check(free.terms?.cancellationSummary == "You’re on the Free plan. There’s nothing to cancel.",
              "Free plan explains there is nothing to cancel")

        // Older servers did not send billing_terms; the screen says so instead of inventing terms.
        var object = try! JSONSerialization.jsonObject(with: Data(paidJSON().utf8)) as! [String: Any]
        object.removeValue(forKey: "billing_terms")
        let staleData = try! JSONSerialization.data(withJSONObject: object)
        let stale = PlanSettingsPresentation(try! JSONDecoder().decode(SubscriptionSummary.self, from: staleData))
        check(stale.terms == nil, "missing terms stay absent")
        check(PlanSettingsPresentation.termsUnavailableMessage.contains("Update Anteroom on the server"),
              "missing terms tell the seller to update the server")

        // Public plan catalog wording matches the web.
        let lister = paid.plans.first { $0.id == "lister" }
        check(lister?.summary == "Unlimited items listed · 50 Smart Credits/mo · Auto-delist & Qty sync",
              "plan catalog summary")
        check(lister?.price == "$14.99/mo · $149.90/yr", "plan catalog prices")
        check(paid.plans.first { $0.id == "lister" }?.isCurrent == true, "current plan badge")

        if failures > 0 {
            exit(1)
        }
        print("PlanSettingsTests: OK")
    }
}

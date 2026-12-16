import Foundation

/// Settings → Plan & usage, written the way the web's `PlanSettings.tsx` is.
/// The server sends the billing terms so web and iPhone show the same plain
/// price, trial, renewal, refund and cancellation terms before any checkout.
struct PlanSettingsPresentation: Equatable, Sendable {
    struct Terms: Equatable, Sendable {
        let billingEnabled: Bool
        let price: String
        let trialLabel: String
        let trialSummary: String
        let renewalDate: String
        let renewalSummary: String
        let refundSummary: String
        let cancellationSummary: String
        let canCancel: Bool
        let cancellationURL: URL?
        let supportEmail: String
    }

    struct PlanOption: Equatable, Sendable, Identifiable {
        let id: String
        let name: String
        let tagline: String
        let summary: String
        let price: String
        let isCurrent: Bool
        let recommended: Bool
    }

    static let billingOffNote =
        "Billing isn’t open yet. No payment method is on file and you won’t be charged for your plan."
    static let termsUnavailableMessage =
        "This server didn’t send the plan terms. Update Anteroom on the server to see trial, renewal, and refund terms before paying for a plan."

    let planID: String
    let planName: String
    let planTagline: String
    let planPrice: String
    let unlimited: Bool
    let limitsEnforced: Bool
    let previewNote: String?
    let creditsLabel: String
    let creditsDetail: String
    let creditsProgress: Double?
    let creditsCritical: Bool
    let creditsNearLimit: Bool
    let creditsWarning: String?
    let breakdown: String
    let listedItemsLabel: String
    let listedItemsDetail: String
    let listedItemsProgress: Double?
    let listedItemsCritical: Bool
    let listedItemsWarning: String?
    let creditRates: String
    let terms: Terms?
    let plans: [PlanOption]

    init(_ summary: SubscriptionSummary, accountEmail: String? = nil) {
        let plan = summary.plan
        planID = plan.id
        planName = plan.name
        planTagline = plan.tagline
        planPrice = Self.planPrice(plan)
        unlimited = plan.unlimited
        limitsEnforced = summary.limitsEnforced
        previewNote = !plan.unlimited && !summary.limitsEnforced
            ? "Usage is tracked for preview. Monthly Smart Credit and listing caps aren’t enforced yet, so your listings and AI tools keep working until self-serve upgrades are available."
            : nil

        let creditLimit = summary.credits.limit
        let creditsUsed = summary.credits.used
        if creditLimit == nil {
            creditsLabel = "\(creditsUsed.formatted(.number)) used · Unlimited"
        } else {
            creditsLabel = "\(creditsUsed.formatted(.number)) / \(creditLimit!.formatted(.number))"
        }
        creditsDetail = summary.credits.oneTime
            ? "One-time starter allowance"
            : "Resets \(Self.formatDate(summary.resetsAt)) (UTC)"
        creditsProgress = creditLimit.flatMap { $0 > 0 ? min(1, Double(creditsUsed) / Double($0)) : nil }
        let creditsOver = creditLimit.map { creditsUsed >= $0 } ?? false
        creditsCritical = summary.limitsEnforced && creditsOver
        creditsNearLimit = summary.limitsEnforced && !creditsOver && (creditsProgress ?? 0) >= 0.8
        creditsWarning = Self.creditWarning(summary)
        breakdown = Self.breakdown(summary)

        let itemLimit = summary.listedItems.limit
        let itemsUsed = summary.listedItems.used
        if itemLimit == nil {
            listedItemsLabel = "\(itemsUsed.formatted(.number)) · Unlimited"
        } else {
            listedItemsLabel = "\(itemsUsed.formatted(.number)) / \(itemLimit!.formatted(.number))"
        }
        listedItemsDetail = itemLimit == nil
            ? "Manual listing, imports, and bulk cross-listing never use Smart Credits."
            : "Cross-listing the same item to additional marketplaces counts once. Relists don’t count."
        listedItemsProgress = itemLimit.flatMap { $0 > 0 ? min(1, Double(itemsUsed) / Double($0)) : nil }
        listedItemsCritical = summary.limitsEnforced && itemLimit.map { itemsUsed >= $0 } == true
        listedItemsWarning = Self.listedItemsWarning(summary)

        let weights = summary.creditWeights
        creditRates = "Smart Credit rates: AI listing \(weights.aiListing) credits · Background removal \(weights.photoCutout) credit · AI Studio edit \(weights.photoStudio) credits · Measurement read \(weights.measurementRead) credits · Comps refresh \(weights.compsRefresh) credits · Manual & bulk cross-listing \(weights.manualListing) credits."

        if let billing = summary.billingTerms {
            let canCancel = !plan.unlimited && plan.monthlyPriceCents > 0
            let trialLabel = billing.trialDays == 0
                ? "No free trial"
                : "\(billing.trialDays) \(billing.trialDays == 1 ? "day" : "days")"
            let renewalDate = billing.nextRenewalAt.map(Self.formatDate) ?? "Not scheduled"
            terms = Terms(
                billingEnabled: billing.billingEnabled,
                price: billing.priceSummary,
                trialLabel: trialLabel,
                trialSummary: billing.trialSummary,
                renewalDate: renewalDate,
                renewalSummary: billing.renewalSummary,
                refundSummary: billing.refundSummary,
                cancellationSummary: billing.cancellationSummary,
                canCancel: canCancel,
                cancellationURL: canCancel
                    ? Self.cancellationURL(email: billing.cancellationSupportEmail, accountEmail: accountEmail)
                    : nil,
                supportEmail: billing.cancellationSupportEmail
            )
        } else {
            terms = nil
        }

        plans = summary.plans.map { option in
            PlanOption(
                id: option.id,
                name: option.name,
                tagline: option.tagline,
                summary: Self.planSummary(option),
                price: Self.optionPrice(option),
                isCurrent: option.id == plan.id,
                recommended: option.recommended
            )
        }
    }

    // MARK: Formatting

    static func money(cents: Int) -> String {
        if cents <= 0 { return "$0" }
        return (Double(cents) / 100).formatted(
            .currency(code: "USD").precision(.fractionLength(2)).locale(Locale(identifier: "en_US"))
        )
    }

    static func planPrice(_ plan: SubscriptionCurrentPlan) -> String {
        if plan.unlimited { return "Unmetered" }
        if plan.monthlyPriceCents == 0 { return "Free" }
        if plan.billingInterval == "annual", plan.annualPriceCents > 0 {
            return "\(money(cents: plan.annualPriceCents))/yr"
        }
        return "\(money(cents: plan.monthlyPriceCents))/mo"
    }

    static func optionPrice(_ plan: SubscriptionPlanOption) -> String {
        if plan.monthlyPriceCents == 0 { return "Free" }
        let monthly = "\(money(cents: plan.monthlyPriceCents))/mo"
        guard plan.annualPriceCents > 0 else { return monthly }
        return "\(monthly) · \(money(cents: plan.annualPriceCents))/yr"
    }

    static func planSummary(_ plan: SubscriptionPlanOption) -> String {
        let items = plan.monthlyListedItems.map { "\($0.formatted(.number)) items listed/mo" }
            ?? "Unlimited items listed"
        let credits: String
        if let monthlyCredits = plan.monthlyCredits {
            credits = plan.creditsOneTime
                ? "\(monthlyCredits.formatted(.number)) starter Smart Credits (one-time)"
                : "\(monthlyCredits.formatted(.number)) Smart Credits/mo"
        } else {
            credits = "Unlimited Smart Credits"
        }
        var extras: [String] = []
        if plan.features.growthAutomations {
            extras.append("Automations, Plaid & MCP")
        } else if plan.features.coreSync {
            extras.append("Auto-delist & Qty sync")
        }
        var parts = [items, credits]
        parts.append(contentsOf: extras)
        return parts.joined(separator: " · ")
    }

    static func formatDate(_ iso: String) -> String {
        guard let date = ServerDate.parse(iso) else { return iso }
        var style = Date.FormatStyle(
            date: .omitted,
            time: .omitted,
            locale: Locale(identifier: "en_US"),
            timeZone: utc
        )
        .month(.abbreviated)
        .day()
        .year()
        style.timeZone = utc
        return date.formatted(style)
    }

    static func cancellationURL(email: String, accountEmail: String? = nil) -> URL? {
        let trimmed = email.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let account = accountEmail?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let body = account.isEmpty
            ? "Please cancel my paid Anteroom plan and move me to the Free plan."
            : "Please cancel the paid Anteroom plan for \(account) and move me to the Free plan."
        var components = URLComponents()
        components.scheme = "mailto"
        components.path = trimmed
        components.queryItems = [
            URLQueryItem(name: "subject", value: "Cancel my Anteroom plan"),
            URLQueryItem(name: "body", value: body),
        ]
        return components.url
    }

    private static let utc = TimeZone(identifier: "UTC")!

    private static func breakdown(_ summary: SubscriptionSummary) -> String {
        let entries = summary.credits.breakdown
        var parts: [String] = []
        func add(_ entry: SubscriptionCreditBreakdownEntry, _ singular: String, _ plural: String) {
            guard entry.count > 0 else { return }
            let noun = entry.count == 1 ? singular : plural
            parts.append("\(entry.count.formatted(.number)) \(noun) (\(entry.credits.formatted(.number)) cr)")
        }
        add(entries.aiListing, "AI listing", "AI listings")
        add(entries.photoCutout, "background cut", "background cuts")
        add(entries.photoStudio, "AI Studio edit", "AI Studio edits")
        add(entries.measurementRead, "measurement read", "measurement reads")
        add(entries.compsRefresh, "comps refresh", "comps refreshes")
        let refunds = [entries.aiListingRefund, entries.photoRefund, entries.measurementRefund, entries.compsRefund]
        let refundCount = refunds.reduce(0) { $0 + $1.count }
        let refundCredits = refunds.reduce(0) { $0 + $1.credits }
        if refundCount > 0 {
            parts.append("\(refundCount.formatted(.number)) refunded (\(refundCredits.formatted(.number)) cr)")
        }
        if parts.isEmpty {
            return summary.credits.oneTime ? "No starter Smart Credits spent yet." : "No Smart Credits spent yet this month."
        }
        return parts.joined(separator: " · ")
    }

    private static func creditWarning(_ summary: SubscriptionSummary) -> String? {
        guard let limit = summary.credits.limit, summary.credits.used >= limit else { return nil }
        let used = summary.credits.used.formatted(.number)
        let allowance = limit.formatted(.number)
        if summary.limitsEnforced {
            return summary.credits.oneTime
                ? "Starter Smart Credits are used up. Manual listing, editing, updates, and delisting still work."
                : "Monthly Smart Credits are used up. Manual listing, editing, updates, and delisting still work."
        }
        let kind = summary.credits.oneTime ? "one-time starter" : "monthly"
        return "You’ve passed this plan’s \(allowance)-credit \(kind) allowance (\(used) used). Caps aren’t enforced yet, so AI drafting and AI Studio continue working."
    }

    private static func listedItemsWarning(_ summary: SubscriptionSummary) -> String? {
        guard let limit = summary.listedItems.limit, summary.listedItems.used >= limit else { return nil }
        if summary.limitsEnforced {
            return "You’ve reached this month’s \(limit)-item \(summary.plan.name) limit. Paid plans include unlimited listings."
        }
        let used = summary.listedItems.used.formatted(.number)
        return "You’ve passed the \(limit)-item \(summary.plan.name) monthly threshold (\(used) listed). Listing caps aren’t enforced yet, so manual, bulk, and cross-listing continue working."
    }
}

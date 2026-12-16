import SwiftUI

/// Settings → Plan & usage (web `PlanSettings.tsx`): current plan, Smart Credit
/// and listed-item usage, plain terms shown before any checkout, a one-step
/// cancellation path, and the public plan catalog.
struct PlanSettingsView: View {
    let api: AnteroomAPI

    @Environment(SessionStore.self) private var session
    @State private var summary: SubscriptionSummary?
    @State private var loading = false
    @State private var error: String?

    var body: some View {
        Form {
            Group {
                if let summary {
                    let presentation = PlanSettingsPresentation(summary, accountEmail: session.email)
                    currentPlan(presentation)
                    usage(presentation)
                    terms(presentation)
                    availablePlans(presentation)
                } else if loading {
                    Section {
                        HStack(spacing: 10) {
                            ProgressView()
                            Text("Loading plan…")
                        }
                    }
                }
                if let error {
                    Section {
                        Label(error, systemImage: "exclamationmark.triangle")
                            .foregroundStyle(WorkspaceStyle.destructive)
                        Button("Try again") { Task { await load() } }
                            .disabled(loading)
                    }
                }
            }
            .listRowBackground(WorkspaceStyle.surface)
        }
        .workspaceGroupedList()
        .navigationTitle("Plan & usage")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await load() }
        .task { await load() }
    }

    // MARK: Current plan

    @ViewBuilder
    private func currentPlan(_ presentation: PlanSettingsPresentation) -> some View {
        Section {
            LabeledContent("Plan") {
                Text(presentation.planName)
                    .font(.body.weight(.semibold))
            }
            LabeledContent("Price") {
                Text(presentation.planPrice).monospacedDigit()
            }
            if !presentation.planTagline.isEmpty {
                Text(presentation.planTagline)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
            if let note = presentation.previewNote {
                Text(note)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        } header: {
            Text("Current plan")
        }
    }

    // MARK: Usage

    @ViewBuilder
    private func usage(_ presentation: PlanSettingsPresentation) -> some View {
        Section {
            LabeledContent("Smart Credits") {
                Text(presentation.creditsLabel)
                    .monospacedDigit()
                    .foregroundStyle(creditColor(presentation))
            }
            Text(presentation.creditsDetail)
                .font(.footnote)
                .foregroundStyle(.secondary)
            if let progress = presentation.creditsProgress {
                ProgressView(value: progress)
                    .tint(progressTint(critical: presentation.creditsCritical, near: presentation.creditsNearLimit))
            }
            Text(presentation.breakdown)
                .font(.footnote)
                .foregroundStyle(.secondary)
            if let warning = presentation.creditsWarning {
                Text(warning)
                    .font(.footnote)
                    .foregroundStyle(presentation.creditsCritical ? WorkspaceStyle.destructive : .secondary)
            }
        } header: {
            Text("Smart Credits")
        }

        Section {
            LabeledContent("Items listed this month") {
                Text(presentation.listedItemsLabel)
                    .monospacedDigit()
                    .foregroundStyle(presentation.listedItemsCritical ? WorkspaceStyle.destructive : .primary)
            }
            if let progress = presentation.listedItemsProgress {
                ProgressView(value: progress)
                    .tint(progressTint(critical: presentation.listedItemsCritical, near: false))
            }
            if let warning = presentation.listedItemsWarning {
                Text(warning)
                    .font(.footnote)
                    .foregroundStyle(presentation.listedItemsCritical ? WorkspaceStyle.destructive : .secondary)
            }
        } header: {
            Text("Items listed this month")
        } footer: {
            Text(presentation.listedItemsDetail)
        }

        Section {
            Text(presentation.creditRates)
                .font(.footnote)
                .foregroundStyle(.secondary)
        } header: {
            Text("Smart Credit rates")
        }
    }

    // MARK: Terms

    @ViewBuilder
    private func terms(_ presentation: PlanSettingsPresentation) -> some View {
        Section {
            if let terms = presentation.terms {
                LabeledContent("Price") {
                    Text(terms.price).monospacedDigit()
                }
                LabeledContent("Trial", value: terms.trialLabel)
                Text(terms.trialSummary)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                LabeledContent("Next renewal", value: terms.renewalDate)
                Text(terms.renewalSummary)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Refund terms").font(.subheadline)
                    Text(terms.refundSummary)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
                VStack(alignment: .leading, spacing: 4) {
                    Text("Cancellation").font(.subheadline)
                    Text(terms.cancellationSummary)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                    if terms.canCancel, let url = terms.cancellationURL {
                        Link("Cancel plan", destination: url)
                            .accessibilityIdentifier("cancel-plan")
                    }
                }
            } else {
                Text(PlanSettingsPresentation.termsUnavailableMessage)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        } header: {
            Text("Plan terms")
        } footer: {
            if let terms = presentation.terms, !terms.billingEnabled {
                Text(PlanSettingsPresentation.billingOffNote)
            }
        }
    }

    // MARK: Available plans

    @ViewBuilder
    private func availablePlans(_ presentation: PlanSettingsPresentation) -> some View {
        if !presentation.plans.isEmpty {
            Section {
                ForEach(presentation.plans) { option in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 8) {
                            Text(option.name).font(.subheadline.weight(.medium))
                            if option.isCurrent {
                                planBadge("Current")
                            } else if option.recommended {
                                planBadge("Popular")
                            }
                            Spacer(minLength: 8)
                            Text(option.price)
                                .font(.subheadline)
                                .monospacedDigit()
                        }
                        Text(option.tagline)
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                        Text(option.summary)
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                    .padding(.vertical, 2)
                }
            } header: {
                Text("Available plans")
            } footer: {
                Text(
                    "Every paid plan includes unlimited manual and bulk cross-listing across all 5 marketplaces, native listing forms, auto-delist, and quantity sync. Pro and Business include sharing, auto-offers, auto-relist, Plaid P&L, and MCP. Paid Smart Credits reset on the 1st of each UTC month."
                        + (presentation.limitsEnforced
                            ? ""
                            : " Self-serve plan upgrades aren’t open yet; plan limits stay off until upgrades are available.")
                )
            }
        }
    }

    private func planBadge(_ text: String) -> some View {
        Text(text)
            .font(.caption2)
            .foregroundStyle(.secondary)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .overlay(Capsule().stroke(WorkspaceStyle.border, lineWidth: 1))
    }

    private func creditColor(_ presentation: PlanSettingsPresentation) -> Color {
        if presentation.creditsCritical { return WorkspaceStyle.destructive }
        if presentation.creditsNearLimit { return WorkspaceStyle.warning }
        return .primary
    }

    private func progressTint(critical: Bool, near: Bool) -> Color {
        if critical { return WorkspaceStyle.destructive }
        if near { return WorkspaceStyle.warning }
        return WorkspaceStyle.accent
    }

    private func load() async {
        loading = true
        defer { loading = false }
        do {
            summary = try await api.subscription()
            error = nil
        } catch is CancellationError {
        } catch {
            self.error = error.localizedDescription
        }
    }
}

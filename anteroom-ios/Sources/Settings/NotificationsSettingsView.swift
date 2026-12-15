import SwiftUI
import WebKit

struct NotificationsSettingsView: View {
    let api: AnteroomAPI
    @State private var settings: SellerEmailSettings?
    @State private var draft = SellerEmailPreferences()
    @State private var example: Category = .itemSold
    @State private var preview: SellerEmailPreview?
    @State private var loadError: String?
    @State private var previewError: String?
    @State private var saveError: String?
    @State private var testError: String?
    @State private var saved = false
    @State private var testAccepted = false
    @State private var saving = false
    @State private var sending = false

    private enum Category: String, CaseIterable, Identifiable {
        case itemSold = "item_sold"
        case stillListed = "still_listed"
        case expiredSession = "expired_session"
        case relistGap = "relist_gap"
        case dailySummary = "daily_digest"
        case weeklyReview = "weekly_review"

        var id: Self { self }

        var label: String {
            switch self {
            case .itemSold: "Item sold"
            case .stillListed: "Sold item still listed"
            case .expiredSession: "Marketplace needs to reconnect"
            case .relistGap: "Auto-Relist needs attention"
            case .dailySummary: "Daily listing summary"
            case .weeklyReview: "Weekly business review"
            }
        }
    }

    private var timeZone: String { draft.timezone ?? TimeZone.current.identifier }

    private var previewInput: SellerEmailPreviewInput {
        SellerEmailPreviewInput(preferences: SellerEmailPreferences(
            format: draft.format, includeSku: draft.includeSku, includePrices: draft.includePrices,
            includeMarketplaceStatus: draft.includeMarketplaceStatus
        ), example: example.rawValue)
    }

    var body: some View {
        List {
            if let settings {
                sections(settings)
                    .listRowBackground(WorkspaceStyle.surface)
            } else if let loadError {
                Text(loadError).foregroundStyle(WorkspaceStyle.destructive)
                Button("Try again") { Task { await load() } }
            } else {
                ProgressView("Reading email preferences…")
            }
        }
        .workspaceGroupedList()
        .navigationTitle("Notifications")
        .navigationBarTitleDisplayMode(.inline)
        .task { await load() }
    }

    @ViewBuilder private func sections(_ settings: SellerEmailSettings) -> some View {
        Section {
            Toggle("Email alerts", isOn: $draft.enabled)
            Text(settings.recipient.map { "Emails go to \($0)." } ?? "Verify your account email to receive alerts.")
                .font(.footnote).foregroundStyle(.secondary)
            ForEach(Category.allCases) { category in
                Picker(category.label, selection: mode(for: category)) {
                    Text("Off").tag("off")
                    if category == .weeklyReview {
                        Text("Weekly").tag("weekly")
                    } else {
                        if category != .dailySummary { Text("Instant").tag("instant") }
                        Text("Daily digest").tag("daily")
                    }
                }
            }
            if draft.kinds?["weekly_review"] == "weekly" {
                Picker("Weekly review day", selection: $draft.weeklyReviewDay) {
                    ForEach(0..<7, id: \.self) { day in
                        Text(weekdayLabel(day)).tag(day)
                    }
                }
            }
            Picker("Digest time", selection: $draft.digestHour) {
                ForEach(0..<24, id: \.self) { hour in
                    Text(hourLabel(hour)).tag(hour)
                }
            }
        } header: {
            Text("Seller email alerts")
        } footer: {
            Text("Digest time uses \(timeZone).")
        }
        Section("Email appearance") {
            Picker("Format", selection: $draft.format) {
                Text("HTML").tag("html")
                Text("Plain text").tag("plain")
            }
            Toggle("SKU and bin", isOn: $draft.includeSku)
            Toggle("Prices and estimated profit", isOn: $draft.includePrices)
            Toggle("Marketplace status", isOn: $draft.includeMarketplaceStatus)
            Button(saving ? "Saving…" : "Save preferences") { Task { await save() } }
                .disabled(saving || draft == settings.preferences)
            if let saveError { Text(saveError).foregroundStyle(WorkspaceStyle.destructive) }
            if saved && draft == settings.preferences { Text("Preferences saved.").font(.footnote) }
        }
        Section("Email preview") {
            Picker("Example email", selection: $example) {
                ForEach(Category.allCases) { category in
                    Text(category.label).tag(category)
                }
            }
            if let preview {
                if let html = preview.html {
                    SellerEmailHTMLPreview(html: html)
                        .frame(height: 400)
                        .accessibilityLabel("Email preview")
                } else {
                    Text(preview.text).font(.footnote.monospaced()).textSelection(.enabled)
                }
            } else if previewError == nil {
                ProgressView("Updating preview…")
            }
            if let previewError { Text(previewError).foregroundStyle(WorkspaceStyle.destructive) }
            Button(sending ? "Sending…" : "Send test email") { Task { await send() } }
                .disabled(!settings.sendingAvailable || sending)
            if !settings.sendingAvailable {
                Text("Sending is unavailable for this account.").font(.footnote).foregroundStyle(.secondary)
            }
            if testAccepted { Text("Test email accepted by the provider.").font(.footnote) }
            if let testError { Text(testError).foregroundStyle(WorkspaceStyle.destructive) }
        }
        .task(id: previewInput) { await refreshPreview() }
    }

    private func mode(for category: Category) -> Binding<String> {
        Binding(get: { draft.kinds?[category.rawValue] ?? "off" }, set: { value in
            var kinds = draft.kinds ?? [:]
            kinds[category.rawValue] = value
            draft.kinds = kinds
        })
    }

    private func hourLabel(_ hour: Int) -> String {
        let date = Date(timeIntervalSince1970: Double(hour * 3600))
        return date.formatted(Date.FormatStyle(date: .omitted, time: .shortened, timeZone: .gmt))
    }

    private func weekdayLabel(_ day: Int) -> String {
        ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][max(0, min(6, day))]
    }

    private func load() async {
        loadError = nil
        do {
            let value = try await api.sellerEmailSettings()
            settings = value
            draft = value.preferences
        } catch where !Task.isCancelled {
            loadError = error.localizedDescription
        } catch {}
    }

    private func refreshPreview() async {
        previewError = nil
        do {
            try await Task.sleep(for: .milliseconds(200))
            let rendered = try await api.sellerEmailPreview(previewInput)
            try Task.checkCancellation()
            preview = rendered
        } catch where !Task.isCancelled {
            previewError = error.localizedDescription
        } catch {}
    }

    private func save() async {
        saving = true
        defer { saving = false }
        saveError = nil
        saved = false
        let previous = draft
        var next = previous
        next.timezone = timeZone
        do {
            let value = try await api.saveSellerEmailSettings(next)
            settings = value
            if draft == previous { draft = value.preferences }
            saved = true
        } catch { saveError = error.localizedDescription }
    }

    private func send() async {
        sending = true
        defer { sending = false }
        testError = nil
        testAccepted = false
        do {
            let result = try await api.sendSellerEmailTest(previewInput)
            testAccepted = result.accepted
        } catch { testError = error.localizedDescription }
    }
}

private struct SellerEmailHTMLPreview: UIViewRepresentable {
    let html: String

    final class Coordinator: NSObject, WKNavigationDelegate {
        var html: String?

        func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
            action.navigationType == .linkActivated ? .cancel : .allow
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.defaultWebpagePreferences.allowsContentJavaScript = false
        let view = WKWebView(frame: .zero, configuration: config)
        view.navigationDelegate = context.coordinator
        return view
    }

    func updateUIView(_ view: WKWebView, context: Context) {
        if context.coordinator.html != html {
            context.coordinator.html = html
            view.loadHTMLString(html, baseURL: nil)
        }
    }
}

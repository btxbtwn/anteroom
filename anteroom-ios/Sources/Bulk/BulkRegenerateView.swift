import SwiftUI

/// Rewrite independent listings concurrently, keeping seller inputs and photos.
/// Bulk listing uses `.generate` for drafts it just made: nothing to clear,
/// and it starts on its own, like the web's Create & generate.
struct BulkRegenerateView: View {
    enum Mode { case rewrite, generate }

    let api: AnteroomAPI
    let listings: [ConversationSummary]
    var mode: Mode = .rewrite
    let onFinished: () -> Void

    enum ItemState { case waiting, working(String), done, failed(String), skipped }

    @Environment(\.dismiss) private var dismiss
    @State private var states: [String: ItemState] = [:]
    @State private var running = false
    @State private var started = false
    @State private var stopRequested = false
    @State private var ready: Bool?
    @State private var problem: String?

    var body: some View {
        NavigationStack {
            List {
                Group {
                    Section {
                        Text(started ? summary : mode == .generate ? "Writes each draft from its photos and item details. Results are saved as drafts; nothing is listed or sent." : "Rewrites each listing from its photos and item details. Photos, measurements, flaws, cost, labels and notes stay. Results are saved as drafts; nothing is listed or sent.")
                            .font(.footnote).foregroundStyle(.secondary)
                        if let problem {
                            Label(problem, systemImage: "exclamationmark.triangle").foregroundStyle(WorkspaceStyle.destructive).font(.footnote)
                        }
                    }
                    Section {
                        ForEach(listings) { listing in
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(listing.displayTitle).lineLimit(2)
                                    Text(caption(listing)).font(.caption).foregroundStyle(captionColor(listing))
                                }
                                Spacer()
                                if case .working = states[listing.id] { ProgressView() }
                            }
                        }
                    }
                }
                .listRowBackground(WorkspaceStyle.surface)
            }
            .workspaceGroupedList()
            .navigationTitle(mode == .generate ? "Generate \(listings.count)" : "Regenerate \(listings.count)")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    if running {
                        Button(stopRequested ? "Finishing…" : "Finish active") { stopRequested = true }
                            .disabled(stopRequested)
                        Button("Close") { onFinished(); dismiss() }
                    } else {
                        // Bulk listing's drafts exist already, so closing still refreshes inventory.
                        Button(started || mode == .generate ? "Done" : "Cancel") {
                            if started || mode == .generate { onFinished() }
                            dismiss()
                        }
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    if !started {
                        Button(mode == .generate ? "Generate" : "Regenerate") { start() }.fontWeight(.semibold).disabled(ready != true)
                    }
                }
            }
            .task {
                await check()
                if mode == .generate, ready == true, !started { start() }
            }
        }
    }

    private var summary: String { Self.summary(states: states, total: listings.count, mode: mode) }

    static func summary(states: [String: ItemState], total: Int, mode: Mode) -> String {
        let done = states.values.filter { if case .done = $0 { return true } else { return false } }.count
        let failed = states.values.filter { if case .failed = $0 { return true } else { return false } }.count
        let skipped = states.values.filter { if case .skipped = $0 { return true } else { return false } }.count
        let skippedText = skipped == 0 ? "" : " · \(skipped) skipped"
        return "\(done) \(mode == .generate ? "generated" : "rewritten") · \(failed) need attention\(skippedText) · \(total - done - failed - skipped) remaining"
    }

    private func caption(_ listing: ConversationSummary) -> String {
        switch states[listing.id] ?? .waiting {
        case .waiting: return mode == .rewrite && listing.coverPhotoID == nil ? "No photos; will be skipped" : (started ? "Waiting" : "Ready")
        case .working(let step): return step
        case .done: return mode == .generate ? "Generated" : "Rewritten"
        case .failed(let message): return message
        case .skipped: return "Skipped"
        }
    }

    private func captionColor(_ listing: ConversationSummary) -> Color {
        if case .failed = states[listing.id] { return .red }
        return .secondary
    }

    private func check() async {
        do {
            async let capabilities = api.runtime()
            async let status = api.workspaceStatus()
            let (features, workspace) = try await (capabilities, status)
            if !features.features.contains("generation") {
                problem = "Listing generation isn't available on the server yet."
                ready = false
            } else if !workspace.providerConfigured {
                problem = mode == .generate
                    ? "Add an AI provider in Settings → Providers to generate. Your drafts are saved."
                    : "Add an AI provider in Settings → Providers before regenerating."
                ready = false
            } else {
                ready = true
            }
        } catch {
            problem = error.localizedDescription
            ready = false
        }
    }

    private func start() {
        started = true
        running = true
        Task {
            defer { running = false }
            let tasks = listings.map { listing in Task { await rewrite(listing) } }
            for task in tasks { await task.value }
        }
    }

    @MainActor
    private func rewrite(_ listing: ConversationSummary) async {
        if stopRequested { states[listing.id] = .skipped; return }
        // A new draft's summary predates its photos; bulk listing only passes drafts that have some.
        guard mode == .generate || (listing.coverPhotoID != nil && listing.settledAt == nil) else {
            states[listing.id] = .skipped
            return
        }
        do {
            if mode == .rewrite {
                states[listing.id] = .working("Clearing the generated listing…")
                try await api.resetListing(listing.id, keepInputs: true)
            }
            states[listing.id] = .working("Generating…")
            try await api.runAssistant(listing.id, action: .generate) { frame in
                if frame.event == "status" { states[listing.id] = .working(frame.data) }
            }
            states[listing.id] = .working("Finishing…")
            try await waitUntilIdle(listing.id)
            states[listing.id] = .done
        } catch {
            states[listing.id] = .failed(error.localizedDescription)
        }
    }

    /// Each listing finishes independently after its marketplace fields settle.
    private func waitUntilIdle(_ id: String) async throws {
        for _ in 0..<600 {
            if try await !api.activity(id).busy { return }
            try await Task.sleep(for: .seconds(1))
        }
    }
}

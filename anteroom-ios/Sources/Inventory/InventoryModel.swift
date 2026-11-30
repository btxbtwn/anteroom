import Foundation
import Observation

enum SheetListOutcome: Equatable, Sendable {
    case listed
    case alreadyInFlight
    case failed(String)
}

@MainActor
@Observable
final class InventoryModel {
    let api: AnteroomAPI
    private(set) var listings: [ConversationSummary] = []
    private(set) var preferredMarketplaces: [String] = []
    private(set) var runtime: WorkspaceRuntime?
    private(set) var suggestions: [Suggestion] = []
    private(set) var isLoading = false
    private(set) var hasLoaded = false
    /// When the inventory last came back from the server.
    private(set) var loadedAt: Date?
    var filters = InventoryFilters()
    var activeTab: InventorySheetTab = .overview
    /// Cached `/api/listing-sheet` rows keyed by marketplace → listing ID.
    private(set) var sheetRows: [String: [String: ListingSheetRow]] = [:]
    /// Active load count per marketplace so overlapping loads never clear each other's spinner.
    private(set) var sheetLoadCounts: [String: Int] = [:]
    private(set) var sheetErrors: [String: String] = [:]
    /// Per-listing in-flight List actions so one row never disables the others.
    private(set) var listingInFlight: Set<String> = []
    var error: String?
    /// `updatedAt` token each cached sheet row was fetched for (marketplace → listing ID → updatedAt).
    @ObservationIgnored private var sheetRowTokens: [String: [String: String]] = [:]
    /// Monotonic request sequence per `(marketplace, id)` bumped before EVERY batch and
    /// targeted refresh so an older response can never overwrite a newer request's result.
    @ObservationIgnored private var sheetRowRequestSeq: [String: [String: Int]] = [:]
    private struct SheetClaim {
        let token: String
        let sequence: Int
    }
    /// Claims coalesce overlapping prefetches for the same listing version.
    @ObservationIgnored private var sheetInFlightTokens: [String: [String: SheetClaim]] = [:]
    /// Unfetched listings remaining when a chunk in `loadSheet` failed, used by Retry.
    @ObservationIgnored private var sheetFailedListings: [String: [ConversationSummary]] = [:]
    /// The markdown review for the stale listings, read ahead so Mark down opens filled.
    @ObservationIgnored private var markdownPreview: MarkdownPreview?
    /// The latest star write for each item; the next one waits for it.
    @ObservationIgnored private var favoriteWrites: [String: Task<Void, Error>] = [:]
    /// Counts changes to `listings`; the cached queries recompute when it moves.
    private var revision = 0
    @ObservationIgnored private var rowsMemo = QueryMemo<RowsKey, [ConversationSummary]>()
    @ObservationIgnored private var countsMemo = QueryMemo<CountsKey, [StatusTab: Int]>()

    private struct RowsKey: Equatable {
        let revision: Int
        let search: String
        let filters: InventoryFilters
    }

    private struct CountsKey: Equatable {
        let revision: Int
        let search: String
    }

    init(api: AnteroomAPI) {
        self.api = api
    }

    /// Marketplace tabs shown beside Overview (Settings → Where you list, gated by workspace runtime).
    var availableMarketplaceTabs: [String] {
        MarketplaceSheetRules.availableMarketplaceTabs(preferred: preferredMarketplaces, runtime: runtime)
    }

    func isLoadingSheet(_ marketplace: String) -> Bool {
        (sheetLoadCounts[marketplace] ?? 0) > 0
    }

    func canAct(on marketplace: String) -> Bool {
        let effective = runtime ?? .unavailable
        return effective.actionMarketplaces.contains(marketplace)
    }

    func sheetRow(marketplace: String, id: String) -> ListingSheetRow? {
        sheetRows[marketplace]?[id]
    }

    func needsSheetLoad(marketplace: String, listing: ConversationSummary) -> Bool {
        if sheetInFlightTokens[marketplace]?[listing.id]?.token == listing.updatedAt {
            return false
        }
        guard sheetRows[marketplace]?[listing.id] != nil else { return true }
        return sheetRowTokens[marketplace]?[listing.id] != listing.updatedAt
    }

    func reload() async {
        isLoading = true
        defer { isLoading = false }
        // Suggestions, runtime capabilities and marketplace order load beside inventory.
        async let rankedRead = try? api.suggestions()
        async let selectedRead = try? api.selectedMarketplaces()
        async let runtimeRead = try? api.runtime()
        do {
            let rows = try await api.listings()
            try Task.checkCancellation()
            changeListings { $0 = rows }
            hasLoaded = true
            loadedAt = Date()
            error = nil
        } catch let failure where failure.isCancellation {
        } catch {
            self.error = error.localizedDescription
        }
        if let ranked = await rankedRead {
            suggestions = ranked
            prefetchMarkdowns()
        }
        if let selected = await selectedRead { preferredMarketplaces = selected }
        if let loadedRuntime = await runtimeRead { runtime = loadedRuntime }

        // Fall back to Overview if the active marketplace tab is no longer available.
        if case .marketplace(let market) = activeTab, !availableMarketplaceTabs.contains(market) {
            activeTab = .overview
        }

        // Only refresh already-cached rows on the active tab whose `updatedAt` moved,
        // avoiding a full-tab preflight storm on every live event.
        if case .marketplace(let market) = activeTab, let cached = sheetRows[market], !cached.isEmpty {
            let changed = listings.filter { item in
                cached[item.id] != nil && sheetRowTokens[market]?[item.id] != item.updatedAt
            }
            if !changed.isEmpty {
                await loadSheet(marketplace: market, listings: changed)
            }
        }
    }

    /// Retries rows that failed during an earlier sheet batch, falling back to `fallback`.
    func retryFailedSheet(marketplace: String, fallback: [ConversationSummary]) async {
        let failed = sheetFailedListings[marketplace] ?? []
        let targets = failed.isEmpty ? fallback : failed
        await loadSheet(marketplace: marketplace, listings: targets, force: true)
    }

    /// Fetches `/api/listing-sheet` rows for `listings` in chunks of up to 50.
    /// Coalesces overlapping prefetches via `sheetInFlightTokens` and guards every
    /// write with a shared per-row request sequence so slower responses never
    /// overwrite fresher results.
    func loadSheet(marketplace: String, listings batchSource: [ConversationSummary], force: Bool = false) async {
        guard !Task.isCancelled else { return }
        // The inventory owns the fetch. Canceling a view's window must not discard
        // results for rows also needed by its replacement window.
        let fetch = Task { await fetchSheet(marketplace: marketplace, listings: batchSource, force: force) }
        await fetch.value
    }

    private func fetchSheet(marketplace: String, listings batchSource: [ConversationSummary], force: Bool) async {
        var seen = Set<String>()
        var needed: [ConversationSummary] = []
        for item in batchSource {
            guard seen.insert(item.id).inserted else { continue }
            if force || needsSheetLoad(marketplace: marketplace, listing: item) {
                needed.append(item)
            }
        }
        guard !needed.isEmpty else { return }

        var inFlight = sheetInFlightTokens[marketplace] ?? [:]
        var seqMap = sheetRowRequestSeq[marketplace] ?? [:]
        var requestSeqByID: [String: Int] = [:]
        for item in needed {
            let sequence = (seqMap[item.id] ?? 0) + 1
            seqMap[item.id] = sequence
            requestSeqByID[item.id] = sequence
            inFlight[item.id] = SheetClaim(token: item.updatedAt, sequence: sequence)
        }
        sheetInFlightTokens[marketplace] = inFlight
        sheetRowRequestSeq[marketplace] = seqMap

        sheetLoadCounts[marketplace, default: 0] += 1
        defer {
            var currentInFlight = sheetInFlightTokens[marketplace] ?? [:]
            for (id, sequence) in requestSeqByID where currentInFlight[id]?.sequence == sequence {
                currentInFlight.removeValue(forKey: id)
            }
            if currentInFlight.isEmpty {
                sheetInFlightTokens.removeValue(forKey: marketplace)
            } else {
                sheetInFlightTokens[marketplace] = currentInFlight
            }

            let remaining = max(0, (sheetLoadCounts[marketplace] ?? 1) - 1)
            if remaining == 0 {
                sheetLoadCounts.removeValue(forKey: marketplace)
            } else {
                sheetLoadCounts[marketplace] = remaining
            }
        }

        var start = 0
        while start < needed.count {
            let end = min(start + 50, needed.count)
            let chunk = Array(needed[start..<end])
            let ids = chunk.map(\.id)
            let tokensByID = Dictionary(uniqueKeysWithValues: chunk.map { ($0.id, $0.updatedAt) })
            do {
                let response = try await api.listingSheet(marketplace: marketplace, ids: ids)
                try Task.checkCancellation()
                var current = sheetRows[marketplace] ?? [:]
                var tokens = sheetRowTokens[marketplace] ?? [:]
                var succeededIDs = Set<String>()
                for (id, row) in response.listings ?? [:] {
                    guard let sequence = requestSeqByID[id], tokensByID[id] != nil,
                          sheetRowRequestSeq[marketplace]?[id] == sequence else { continue }
                    succeededIDs.insert(id)
                    current[id] = row
                    if let token = tokensByID[id] {
                        tokens[id] = token
                    }
                }
                sheetRows[marketplace] = current
                sheetRowTokens[marketplace] = tokens
                clearSheetFailures(marketplace: marketplace, ids: succeededIDs)
            } catch let failure where failure.isCancellation {
                return
            } catch {
                let failed = needed[start...].filter {
                    sheetRowRequestSeq[marketplace]?[$0.id] == requestSeqByID[$0.id]
                }
                if !failed.isEmpty {
                    var merged = sheetFailedListings[marketplace] ?? []
                    let failedIDs = Set(failed.map(\.id))
                    merged.removeAll { failedIDs.contains($0.id) }
                    merged.append(contentsOf: failed)
                    sheetFailedListings[marketplace] = merged
                    sheetErrors[marketplace] = error.localizedDescription
                }
                break
            }
            start = end
        }
    }

    private func clearSheetFailures(marketplace: String, ids: Set<String>) {
        guard let failed = sheetFailedListings[marketplace] else { return }
        let remaining = failed.filter { !ids.contains($0.id) }
        sheetFailedListings[marketplace] = remaining.isEmpty ? nil : remaining
        if remaining.isEmpty { sheetErrors[marketplace] = nil }
    }

    /// Scoped refresh for a single listing after a Quick Edit save or List action.
    @discardableResult
    func refreshSheetRow(marketplace: String, id: String) async -> ListingSheetRow? {
        let tokenBefore = listings.first(where: { $0.id == id })?.updatedAt
        var seqMap = sheetRowRequestSeq[marketplace] ?? [:]
        let mySeq = (seqMap[id] ?? 0) + 1
        seqMap[id] = mySeq
        sheetRowRequestSeq[marketplace] = seqMap

        do {
            let response = try await api.listingSheet(marketplace: marketplace, ids: [id])
            try Task.checkCancellation()
            guard let updated = response.listings?[id] else { return sheetRows[marketplace]?[id] }
            guard sheetRowRequestSeq[marketplace]?[id] == mySeq else {
                return sheetRows[marketplace]?[id]
            }

            var existing = sheetRows[marketplace] ?? [:]
            existing[id] = updated
            sheetRows[marketplace] = existing

            var tokens = sheetRowTokens[marketplace] ?? [:]
            if let tokenBefore, listings.first(where: { $0.id == id })?.updatedAt == tokenBefore {
                tokens[id] = tokenBefore
            } else {
                tokens.removeValue(forKey: id)
            }
            sheetRowTokens[marketplace] = tokens
            clearSheetFailures(marketplace: marketplace, ids: [id])
            return updated
        } catch {
            // Keep the last cached row if the background refresh fails.
            return sheetRows[marketplace]?[id]
        }
    }

    /// Lists one listing on `marketplace` after explicit seller confirmation.
    func listFromSheet(
        listing: ConversationSummary,
        marketplace: String,
        revisionID: String,
        confirmation: SellerConfirmation
    ) async -> SheetListOutcome {
        guard !listingInFlight.contains(listing.id) else { return .alreadyInFlight }
        listingInFlight.insert(listing.id)
        defer { listingInFlight.remove(listing.id) }
        do {
            try await api.listOnMarketplace(listing.id, marketplace: marketplace, revisionID: revisionID,
                                            confirmation: confirmation)
            _ = await refreshSheetRow(marketplace: marketplace, id: listing.id)
            Task { await reload() }
            return .listed
        } catch {
            return .failed(error.localizedDescription)
        }
    }

    // MARK: Mark down prices

    private struct MarkdownPreview {
        let ids: [String]
        let asked: Date
        let task: Task<[MarkdownReviewRow], Error>
    }

    /// The stale listings the batch markdown offers.
    var staleListingIDs: [String] {
        suggestions.filter { $0.kind == "stale_active" }.map(\.conversationID)
    }

    /// Reads the markdown review for the stale listings in the background, at
    /// most every five minutes for the same listings. Nothing is saved: the
    /// seller still reviews each price, and Save sends each row's revision, so
    /// a listing changed since is skipped rather than overwritten.
    private func prefetchMarkdowns(now: Date = Date()) {
        let ids = staleListingIDs
        guard !ids.isEmpty else { return markdownPreview = nil }
        if let kept = markdownPreview, kept.ids == ids, now.timeIntervalSince(kept.asked) < 300 { return }
        let task = Task { [api] in try await api.previewMarkdowns(ids: ids) }
        markdownPreview = MarkdownPreview(ids: ids, asked: now, task: task)
    }

    /// The review read ahead for exactly these listings, if there is one.
    func markdownReview(for ids: [String]) -> Task<[MarkdownReviewRow], Error>? {
        guard let kept = markdownPreview, kept.ids == ids else { return nil }
        return kept.task
    }

    /// Titles to show while a markdown review loads.
    func titles(for ids: [String]) -> [String: String] {
        let wanted = Set(ids)
        var titles: [String: String] = [:]
        for suggestion in suggestions where wanted.contains(suggestion.conversationID) {
            titles[suggestion.conversationID] = suggestion.title
        }
        for listing in listings where titles[listing.id] == nil && wanted.contains(listing.id) {
            titles[listing.id] = listing.displayTitle
        }
        return titles
    }

    /// After markdowns are saved, the next review is read again.
    func forgetMarkdownReview() {
        markdownPreview = nil
    }

    /// Coming back to the app reloads, unless the inventory is under 30 seconds old.
    func shouldReloadOnReturn(now: Date = Date()) -> Bool {
        InventoryQuery.isStale(loadedAt: loadedAt, now: now)
    }

    /// Marketplace work changes a row's state only while that row is in progress.
    var hasWorkInProgress: Bool { InventoryQuery.hasWorkInProgress(listings) }

    /// Every change to the rows goes through here, so the cached queries recompute.
    private func changeListings(_ change: (inout [ConversationSummary]) -> Void) {
        change(&listings)
        revision += 1
    }

    /// Cached: the screen redraws on every selection tap.
    func rows(search: String) -> [ConversationSummary] {
        rowsMemo.value(for: RowsKey(revision: revision, search: search, filters: filters)) {
            InventoryQuery.rows(listings, search: search, filters: filters)
        }
    }

    func counts(search: String) -> [StatusTab: Int] {
        countsMemo.value(for: CountsKey(revision: revision, search: search)) {
            InventoryQuery.counts(listings, search: search)
        }
    }

    /// Facet counts are taken over the tab in front of the seller.
    func facetSource(search: String) -> [ConversationSummary] {
        let needle = search.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return listings.filter { InventoryQuery.matchesSearch($0, needle) && InventoryQuery.inTab($0, filters.status) }
    }

    func marketplaceOptions() -> [String] {
        InventoryQuery.marketplaceOptions(listings, preferred: preferredMarketplaces, includeUnused: false)
    }

    func notListedMarketplaceOptions() -> [String] {
        InventoryQuery.marketplaceOptions(listings, preferred: preferredMarketplaces, includeUnused: true)
    }

    func toggleMarketplace(_ id: String) {
        filters.toggleMarketplace(id)
    }

    func toggleNotListedMarketplace(_ id: String) {
        filters.toggleNotListedMarketplace(id)
    }

    func toggleNotListedAnywhere() {
        filters.toggleNotListedAnywhere()
    }

    /// Creates an untitled draft and returns it for the editor to open.
    func createListing() async -> ConversationSummary? {
        do {
            let listing = try await api.createListing()
            changeListings { rows in
                rows.removeAll { $0.id == listing.id }
                rows.insert(listing, at: 0)
            }
            // A new listing is a draft; show it among them when the seller comes back.
            filters.status = .draft
            return listing
        } catch {
            self.error = error.localizedDescription
            return nil
        }
    }

    /// Removes a draft made with New listing when the seller leaves it without
    /// adding a photo, a note, a detail or a message. Anything unclear keeps it,
    /// and so do photos still uploading.
    func discardIfUntouched(_ id: String) async {
        guard EditorDraftStore.load(id) == nil,
              EditorDraftStore.recoveryCopies(id)?.isEmpty == true,
              !PhotoUploadTracker.shared.isUploading(id) else { return }
        do {
            guard try await api.discardBlankListing(id) else { return }
            changeListings { rows in rows.removeAll { $0.id == id } }
        } catch {
            // Keeping an empty draft is harmless; deleting one by mistake is not.
        }
    }

    func rename(_ listing: ConversationSummary, to title: String) async {
        do {
            try await api.rename(listing.id, title: title)
            await reload()
        } catch {
            self.error = error.localizedDescription
        }
    }

    /// The star changes at once and goes back if the server refuses it. Each
    /// item's writes go out one after another, so the last tap is what is saved.
    func setFavorite(_ listing: ConversationSummary, _ favorite: Bool) async {
        func mark(_ on: Bool) {
            changeListings { rows in
                if let index = rows.firstIndex(where: { $0.id == listing.id }) { rows[index].favorite = on }
            }
        }
        mark(favorite)
        let previous = favoriteWrites[listing.id]
        let write = Task {
            _ = try? await previous?.value
            _ = try await api.setFavorite(listing.id, favorite: favorite)
        }
        favoriteWrites[listing.id] = write
        do {
            try await write.value
            if favoriteWrites[listing.id] == write { favoriteWrites[listing.id] = nil }
        } catch {
            // A newer tap is on its way and decides the star.
            guard favoriteWrites[listing.id] == write else { return }
            favoriteWrites[listing.id] = nil
            mark(!favorite)
            self.error = (favorite ? "Could not add to favorites. " : "Could not remove from favorites. ")
                + error.localizedDescription
        }
    }

    func delete(_ listing: ConversationSummary) async {
        do {
            try await api.deleteListing(listing.id)
            changeListings { rows in rows.removeAll { $0.id == listing.id } }
        } catch {
            self.error = error.localizedDescription
        }
    }
}

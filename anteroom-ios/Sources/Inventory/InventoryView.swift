import SwiftUI

/// On iPhone, and in a narrow iPad window, the list pushes the editor. With
/// room for both (a regular-width iPad window), the list stays on the left and
/// the open listing fills the right, as in Mail.
struct InventoryView: View {
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.horizontalSizeClass) private var sizeClass
    @Environment(LiveChanges.self) private var live: LiveChanges?
    @State private var model: InventoryModel
    @State private var search = ""
    @State private var path: [ConversationSummary] = []
    /// The listing in the editor beside the list, in the side-by-side layout.
    @State private var open: ConversationSummary?
    @State private var creatingListing = false
    /// Drafts made with New listing while this screen was open; leaving one
    /// untouched removes it.
    @State private var created: Set<String> = []
    @State private var bulkListing = false
    @State private var renaming: ConversationSummary?
    @State private var newTitle = ""
    @State private var deleting: ConversationSummary?
    @State private var selecting = false
    @State private var selected: Set<String> = []
    @State private var bulk: BulkAction?
    @State private var templating: ConversationSummary?
    /// Listing open in Quick Edit on a marketplace tab; switches in place on Next draft.
    @State private var quickEditListingID: String?
    /// Pending 2-step confirmation for a row-level List button on a marketplace tab.
    @State private var pendingRowList: RowListTarget?
    @State private var pendingRowListRequest: SellerConfirmationRequest?
    @State private var sheetListError: String?
    /// Marketplace tab to open when navigating from Quick Edit's "Open form".
    @State private var preferredEditorTab = "general"

    private struct RowListTarget: Equatable {
        let listing: ConversationSummary
        let marketplace: String
        let revisionID: String
    }

    init(api: AnteroomAPI) {
        _model = State(initialValue: InventoryModel(api: api))
    }

    private var sideBySide: Bool { sizeClass == .regular }

    var body: some View {
        Group {
            if sideBySide {
                NavigationSplitView {
                    // The system's 320-point column folds New listing and Bulk
                    // listing into a More menu; this width keeps them visible.
                    inventory.navigationSplitViewColumnWidth(min: 380, ideal: 420, max: 480)
                } detail: {
                    NavigationStack {
                        if let open {
                            editor(open).id("\(open.id)-\(preferredEditorTab)")
                        } else {
                            ContentUnavailableView("No listing open", systemImage: "tag",
                                                   description: Text("Choose a listing to edit it here."))
                        }
                    }
                }
            } else {
                NavigationStack(path: $path) {
                    inventory.navigationDestination(for: ConversationSummary.self) { editor($0) }
                }
            }
        }
        // Resizing an iPad window can switch layouts; the open listing stays open.
        .onChange(of: sideBySide) { _, wide in
            if wide {
                open = path.first
            } else {
                path = open.map { [$0] } ?? []
            }
        }
        // Back on the list, the next row opens on General. A tap gesture on the
        // row would do this too, but it takes the tap from the row's link.
        .onChange(of: path.isEmpty) { _, empty in
            if empty { preferredEditorTab = "general" }
        }
        .onChange(of: model.listings.map(\.id)) { _, ids in
            if let listing = open, !ids.contains(listing.id) { open = nil }
            if let id = quickEditListingID, !ids.contains(id) { quickEditListingID = nil }
        }
    }

    private func editor(_ listing: ConversationSummary) -> some View {
        ListingEditorView(api: model.api, listing: listing, initialTab: preferredEditorTab, onLeave: { hasChanges in
            // The editor has stashed its changes before cleanup. A pushed
            // picker, tab switch or layout change can hide it while it stays selected.
            guard !hasChanges, !path.contains(where: { $0.id == listing.id }), open?.id != listing.id else { return }
            left([listing.id])
        }) { Task { await model.reload() } }
    }

    /// Opens the listing beside the list, or pushes it on iPhone.
    private func show(_ listing: ConversationSummary, tab: String = "general") {
        preferredEditorTab = tab
        if sideBySide {
            open = listing
        } else {
            path.append(listing)
        }
    }

    /// The web's phone row (sidebar/ListingRow.tsx): no disclosure chevron, and
    /// the row's actions behind one full-size "…" button.
    private func link(_ listing: ConversationSummary, hint: String?) -> some View {
        let row = ListingRow(api: model.api, listing: listing, hint: hint, selling: model.preferredMarketplaces)
        return HStack(spacing: 0) {
            if sideBySide {
                Button {
                    preferredEditorTab = "general"
                    open = listing
                } label: {
                    row.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(open?.id == listing.id ? .isSelected : [])
            } else {
                row.frame(maxWidth: .infinity, alignment: .leading)
                    .background { NavigationLink(value: listing) { EmptyView() }.opacity(0) }
            }
            if !selecting {
                Menu { actions(listing) } label: {
                    Image(systemName: "ellipsis")
                        .font(.body)
                        .foregroundStyle(WorkspaceStyle.mutedText)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.borderless)
                .accessibilityLabel("Actions for \(listing.displayTitle)")
            }
        }
    }

    private func marketplaceRow(_ listing: ConversationSummary, marketplace: String) -> some View {
        let sheetRow = model.sheetRow(marketplace: marketplace, id: listing.id)
        let status = MarketplaceSheetRules.rowStatus(listing: listing, marketplace: marketplace, sheetRow: sheetRow)
        let summary = MarketplaceSheetRules.scanSummary(marketplace: marketplace, sheetRow: sheetRow)
        let price = MarketplaceSheetRules.priceLabel(
            marketplace: marketplace,
            sheetRow: sheetRow,
            document: nil,
            fallbackPrice: listing.price
        )
        let canList = MarketplaceSheetRules.canListFromSheet(
            listing: listing,
            status: status,
            sheetRow: sheetRow,
            canAct: model.canAct(on: marketplace)
        )
        let inFlight = model.listingInFlight.contains(listing.id)
        let isLoadingSheet = model.isLoadingSheet(marketplace) && sheetRow == nil

        return MarketplaceScanRow(
            api: model.api,
            listing: listing,
            marketplace: marketplace,
            status: status,
            summary: summary,
            priceLabel: price,
            canList: canList,
            isListingInFlight: inFlight,
            isLoadingSheet: isLoadingSheet,
            selecting: selecting,
            onTap: {
                quickEditListingID = listing.id
            },
            onList: {
                guard let rev = sheetRow?.revisionID, !rev.isEmpty else { return }
                Task {
                    do {
                        var adRate: String?
                        if marketplace == "ebay" {
                            let doc = try await model.api.listing(listing.id)
                            guard model.activeTab == .marketplace(marketplace) else { return }
                            guard doc.currentRevisionID == rev else {
                                sheetListError = "This listing changed. Refresh before listing on eBay."
                                return
                            }
                            adRate = SellerConfirmationRequest.ebayPromotion(in: doc.listing)
                        }
                        pendingRowList = RowListTarget(listing: listing, marketplace: marketplace, revisionID: rev)
                        pendingRowListRequest = SellerConfirmationRequest.list(
                            title: listing.displayTitle, marketplace: marketplace, priceLabel: price, ebayPromotion: adRate
                        )
                    } catch {
                        sheetListError = error.localizedDescription
                    }
                }
            }
        )
    }

    @ViewBuilder
    private func actions(_ listing: ConversationSummary) -> some View {
        if case .marketplace(let market) = model.activeTab {
            Button("Quick edit", systemImage: "slider.horizontal.3") {
                quickEditListingID = listing.id
            }
            Button("Open full form", systemImage: "square.and.pencil") {
                show(listing, tab: market)
            }
            Divider()
        }
        Button(listing.favorite ? "Remove from favorites" : "Add to favorites",
               systemImage: listing.favorite ? "star.slash" : "star") {
            Task { await model.setFavorite(listing, !listing.favorite) }
        }
        Button("Rename", systemImage: "pencil") {
            newTitle = listing.title ?? ""
            renaming = listing
        }
        Button("Copy listing", systemImage: "doc.on.doc") { bulk = .copy([listing.id]) }
        Button("Listing templates", systemImage: "rectangle.stack") { templating = listing }
        Button("Delete", systemImage: "trash", role: .destructive) { deleting = listing }
    }

    private var inventory: some View {
        @Bindable var model = model
        let counts = model.counts(search: search)
        let rows = model.rows(search: search)
        let hints = Suggestion.hints(model.suggestions)
        let stale = model.staleListingIDs
        let activeMarketplace = model.activeTab.marketplace
        let initialWindow = Array(rows.prefix(50))
        let initialWindowKey = initialWindow.map { "\($0.id):\($0.updatedAt)" }.joined(separator: ",")
        return VStack(spacing: 0) {
            MarketplaceTabsBar(marketplaces: model.availableMarketplaceTabs, selection: $model.activeTab)
            StatusTabs(tabs: StatusTab.allCases, counts: counts, selection: $model.filters.status)
            List(selection: $selected) {
            if let market = activeMarketplace, let sheetError = model.sheetErrors[market] {
                HStack(spacing: 8) {
                    Image(systemName: "exclamationmark.triangle")
                        .foregroundStyle(WorkspaceStyle.warning)
                    Text(sheetError)
                        .font(.footnote)
                        .foregroundStyle(WorkspaceStyle.mutedText)
                    Spacer()
                    Button("Retry") {
                        Task { await model.retryFailedSheet(marketplace: market, fallback: initialWindow) }
                    }
                    .font(.footnote.weight(.medium))
                }
                .listRowSeparator(.hidden)
                .listRowBackground(Color.clear)
            }
            // Suggestions show on each listing's own row; only the batch markdown needs a place of its own.
            if activeMarketplace == nil && !selecting && !stale.isEmpty {
                Button(stale.count == 1 ? "Mark down 1 stale listing" : "Mark down \(stale.count) stale listings",
                       systemImage: "tag") { bulk = .markdown(stale) }
                    .font(.footnote)
                    .accessibilityHint("Review a lower price for each stale listing. Saves in Anteroom only.")
                    .listRowSeparator(.hidden)
                    .listRowBackground(Color.clear)
            }
            ForEach(rows) { listing in
                inventoryListRow(
                    listing,
                    rows: rows,
                    activeMarketplace: activeMarketplace,
                    hints: hints
                )
            }
        }
        .listStyle(.plain)
        .environment(\.editMode, .constant(selecting ? .active : .inactive))
        .overlay { emptyState(rows: rows) }
        .navigationTitle("Inventory")
        .navigationBarTitleDisplayMode(.inline)
        .scrollContentBackground(.hidden)
        .background(WorkspaceStyle.sidebar)
        .toolbarBackground(WorkspaceStyle.sidebar, for: .navigationBar)
        .toolbarBackground(.visible, for: .navigationBar)
        .searchable(text: $search, prompt: "Search title or SKU")
        .refreshable {
            await model.reload()
            if let market = model.activeTab.marketplace {
                await model.loadSheet(marketplace: market, listings: Array(model.rows(search: search).prefix(50)), force: true)
            }
        }
        }
        // The tab pills sit above the list, so the whole column needs the sidebar color, not only the list.
        .background(WorkspaceStyle.sidebar)
        .task(id: "\(model.activeTab.id)|\(initialWindowKey)") {
            if let market = model.activeTab.marketplace {
                await model.loadSheet(marketplace: market, listings: initialWindow)
            }
        }
        .task { if !model.hasLoaded { await model.reload() } }
        .reloadingOnReturn(when: !model.hasLoaded && model.error != nil) { await model.reload() }
        // Listings change on other devices; catch up when the app comes back
        // after a while (a quick switch away keeps what's on screen).
        .onChange(of: scenePhase) { _, phase in
            if phase == .active && model.hasLoaded && model.shouldReloadOnReturn() { Task { await model.reload() } }
        }
        // And live, while the app is open; a burst of changes reloads once.
        .task(id: live?.listings) {
            guard model.hasLoaded, (live?.listings ?? 0) > 0 else { return }
            try? await Task.sleep(for: .milliseconds(1500))
            if !Task.isCancelled { await model.reload() }
        }
        // Marketplace work moves a row on only while it is listing, updating or generating.
        .task(id: live?.jobs) {
            guard model.hasLoaded, (live?.jobs ?? 0) > 0, model.hasWorkInProgress else { return }
            try? await Task.sleep(for: .milliseconds(1500))
            if !Task.isCancelled { await model.reload() }
        }
        .toolbar {
            ToolbarItemGroup(placement: .topBarLeading) {
                InventoryFilterMenu(model: model, search: search)
                sortMenu
            }
            ToolbarItem(placement: .topBarTrailing) {
                Button(selecting ? "Done" : "Select") {
                    selecting.toggle()
                    selected = []
                }
                .frame(minHeight: 44)
                .disabled(model.listings.isEmpty)
            }
            if selecting {
                ToolbarItemGroup(placement: .bottomBar) {
                    let visible = Set(rows.map(\.id))
                    Button(visible.isSubset(of: selected) && !visible.isEmpty ? "Deselect all" : "Select all") {
                        selected = visible.isSubset(of: selected) ? [] : visible
                    }
                    Spacer()
                    Text("\(selected.count) selected").font(.footnote).foregroundStyle(.secondary)
                    Spacer()
                    Menu("Actions") {
                        Button("Edit fields", systemImage: "square.and.pencil") { bulk = .edit(ordered(rows)) }
                        Button("Copy items", systemImage: "doc.on.doc") { bulk = .copy(ordered(rows)) }
                        Button("Mark down prices", systemImage: "tag") { bulk = .markdown(ordered(rows)) }
                        Button("Regenerate", systemImage: "arrow.triangle.2.circlepath") { bulk = .regenerate(ordered(rows)) }
                        Button("Delete", systemImage: "trash", role: .destructive) { bulk = .delete(ordered(rows)) }
                    }
                    .disabled(selected.isEmpty || selected.count > 300)
                }
            }
            ToolbarItem(placement: .topBarTrailing) {
                Button("Bulk listing", systemImage: "square.stack.3d.up") { bulkListing = true }
                    .frame(minWidth: 44, minHeight: 44)
                    .accessibilityHint("Make many drafts from one batch of photos")
            }
            ToolbarItem(placement: .topBarTrailing) {
                Button("New listing", systemImage: "plus", action: newListing)
                    .disabled(creatingListing)
                    .frame(minWidth: 44, minHeight: 44)
                    .accessibilityHint("Create a draft, then add photos and item details")
            }
        }
        .alert("Rename listing", isPresented: renameShown) {
            TextField("Title", text: $newTitle)
            Button("Cancel", role: .cancel) {}
            Button("Rename") {
                let title = newTitle.trimmingCharacters(in: .whitespacesAndNewlines)
                if let listing = renaming, !title.isEmpty { Task { await model.rename(listing, to: title) } }
            }
        }
        .confirmationDialog(deleteTitle, isPresented: deleteShown, titleVisibility: .visible) {
            Button("Delete", role: .destructive) {
                if let listing = deleting { Task { await model.delete(listing) } }
            }
        } message: {
            Text("This removes the listing and its photos from Anteroom.")
        }
        .alert("Something went wrong", isPresented: errorShown) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(model.error ?? "")
        }
        .sheet(item: $templating) { listing in
            ListingTemplatesSheet(api: model.api, listingID: listing.id) { Task { await model.reload() } }
        }
        .sheet(isPresented: $bulkListing) {
            BulkListingView(api: model.api) { Task { await model.reload() } }
        }
        .sheet(item: $bulk) { action in
            switch action {
            case .edit(let ids):
                BulkEditView(api: model.api, ids: ids) { finishBulk() }
            case .delete(let ids):
                BulkDeleteView(api: model.api, ids: ids) { finishBulk() }
            case .copy(let ids):
                BulkCopyView(api: model.api, ids: ids) { finishBulk() }
            case .markdown(let ids):
                BulkMarkdownView(api: model.api, ids: ids, titles: model.titles(for: ids),
                                 prefetched: model.markdownReview(for: ids)) { finishBulk() }
            case .regenerate(let ids):
                BulkRegenerateView(api: model.api, listings: ids.compactMap { id in model.listings.first { $0.id == id } }) { finishBulk() }
            }
        }
        .sheet(isPresented: quickEditPresented) {
            if let market = activeMarketplace,
               let id = quickEditListingID,
               let listing = rows.first(where: { $0.id == id }) ?? model.listings.first(where: { $0.id == id }) {
                MarketplaceQuickEditSheet(
                    api: model.api,
                    listing: listing,
                    marketplace: market,
                    sheetRow: { model.sheetRow(marketplace: market, id: listing.id) },
                    runtime: model.runtime,
                    nextDraftID: MarketplaceSheetRules.nextQuickEditListingID(
                        rows: rows,
                        currentID: listing.id,
                        marketplace: market
                    ),
                    isListingInFlight: model.listingInFlight.contains(listing.id),
                    onSaved: {
                        _ = await model.refreshSheetRow(marketplace: market, id: listing.id)
                    },
                    onSelectListing: { nextID in
                        quickEditListingID = nextID
                    },
                    onOpenFullForm: {
                        quickEditListingID = nil
                        show(listing, tab: market)
                    },
                    onListConfirmed: { revisionID, confirmation in
                        await model.listFromSheet(
                            listing: listing,
                            marketplace: market,
                            revisionID: revisionID,
                            confirmation: confirmation
                        )
                    }
                )
                .id("\(listing.id)-\(market)")
            }
        }
        .sellerConfirmation($pendingRowListRequest) { confirmation in
            guard let target = pendingRowList else { return }
            pendingRowList = nil
            Task {
                if case .failed(let message) = await model.listFromSheet(
                    listing: target.listing,
                    marketplace: target.marketplace,
                    revisionID: target.revisionID,
                    confirmation: confirmation
                ) {
                    sheetListError = message
                }
            }
        }
        .alert("Couldn't list", isPresented: sheetListErrorShown) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(sheetListError ?? "")
        }
        .onChange(of: model.activeTab) { _, _ in
            quickEditListingID = nil
            pendingRowList = nil
            pendingRowListRequest = nil
        }
        .onChange(of: model.availableMarketplaceTabs) { _, tabs in
            if case .marketplace(let market) = model.activeTab, !tabs.contains(market) {
                model.activeTab = .overview
            }
        }
    }

    private var sortMenu: some View {
        let sort = model.filters.sort
        return Menu {
            Picker("Sort by", selection: Binding(get: { sort.field }, set: { model.filters.choose(sort.switching(to: $0)) })) {
                ForEach(ListingSort.Field.allCases) { field in Text(field.label).tag(field) }
            }
            .pickerStyle(.inline)
            if sort.field.orders.count > 1 {
                Picker("Order", selection: Binding(get: { sort }, set: { model.filters.choose($0) })) {
                    ForEach(sort.field.orders, id: \.sort) { order in Text(order.label).tag(order.sort) }
                }
                .pickerStyle(.inline)
            }
        } label: {
            Label("Sort", systemImage: "arrow.up.arrow.down")
        }
        .frame(minWidth: 44, minHeight: 44)
        .accessibilityLabel("Sort listings, \(sort.field.label)\(sort.field.orders.count > 1 ? ", " + (sort.field.orders.first { $0.sort == sort }?.label ?? "") : "")")
    }

    @ViewBuilder
    private func emptyState(rows: [ConversationSummary]) -> some View {
        if rows.isEmpty && model.hasLoaded {
            if model.listings.isEmpty {
                ContentUnavailableView {
                    Label("Your inventory starts here", systemImage: "tag")
                } description: {
                    Text("Create a listing, or make many drafts at once from one batch of photos.")
                } actions: {
                    Button("New listing", action: newListing)
                        .disabled(creatingListing)
                        .workspaceProminentButton()
                        .frame(minHeight: 44)
                    Button("Bulk listing") { bulkListing = true }
                        .frame(minHeight: 44)
                }
            } else if !search.isEmpty {
                ContentUnavailableView.search(text: search)
            } else if model.filters.activeCount == 0 {
                ContentUnavailableView("No \(model.filters.status.label.lowercased()) listings", systemImage: "tag")
            } else {
                ContentUnavailableView {
                    Label("No matching listings", systemImage: "line.3.horizontal.decrease.circle")
                } actions: {
                    Button("Clear filters") {
                        model.filters = InventoryFilters(status: model.filters.status, sort: model.filters.sort)
                    }
                    .frame(minHeight: 44)
                }
            }
        } else if !model.hasLoaded, model.error != nil, !model.isLoading {
            ContentUnavailableView {
                Label("Couldn't load inventory", systemImage: "wifi.exclamationmark")
            } description: {
                Text("Check your connection and try again.")
            } actions: {
                Button("Try again") { Task { await model.reload() } }
                    .disabled(model.isLoading)
                    .workspaceProminentButton()
                    .frame(minHeight: 44)
            }
        } else if !model.hasLoaded && model.isLoading {
            ProgressView()
        }
    }

    @ViewBuilder
    private func inventoryListRow(
        _ listing: ConversationSummary,
        rows: [ConversationSummary],
        activeMarketplace: String?,
        hints: [String: String]
    ) -> some View {
        Group {
            if let market = activeMarketplace {
                marketplaceRow(listing, marketplace: market)
                    .onAppear {
                        prefetchSheetWindow(marketplace: market, listing: listing, rows: rows)
                    }
            } else {
                link(listing, hint: hints[listing.id])
            }
        }
        .listRowSeparator(activeMarketplace == nil ? .hidden : .visible)
        .listRowSeparatorTint(WorkspaceStyle.border)
        .listRowBackground(sideBySide && open?.id == listing.id ? WorkspaceStyle.selected : Color.clear)
        .listRowInsets(EdgeInsets(top: 0, leading: 16, bottom: 0, trailing: activeMarketplace == nil ? 4 : 16))
        // Mail flags from the leading edge; the star sits there too.
        .swipeActions(edge: .leading) {
            Button(listing.favorite ? "Unfavorite" : "Favorite", systemImage: listing.favorite ? "star.slash" : "star") {
                Task { await model.setFavorite(listing, !listing.favorite) }
            }
            .tint(WorkspaceStyle.accent)
        }
        .swipeActions(edge: .trailing) {
            Button("Delete", systemImage: "trash") { deleting = listing }
                .tint(.red)
            Button("Rename", systemImage: "pencil") {
                newTitle = listing.title ?? ""
                renaming = listing
            }
        }
        .contextMenu { actions(listing) }
    }

    private func prefetchSheetWindow(
        marketplace: String,
        listing: ConversationSummary,
        rows: [ConversationSummary]
    ) {
        guard model.needsSheetLoad(marketplace: marketplace, listing: listing),
              let index = rows.firstIndex(where: { $0.id == listing.id }) else { return }
        let end = min(index + 50, rows.count)
        let window = Array(rows[index..<end])
        Task { await model.loadSheet(marketplace: marketplace, listings: window) }
    }

    private var errorShown: Binding<Bool> {
        Binding(get: { model.hasLoaded && model.error != nil }, set: { if !$0 { model.error = nil } })
    }

    private var renameShown: Binding<Bool> {
        Binding(get: { renaming != nil }, set: { if !$0 { renaming = nil } })
    }

    private var deleteShown: Binding<Bool> {
        Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } })
    }

    private var quickEditPresented: Binding<Bool> {
        Binding(
            get: {
                guard let id = quickEditListingID, model.activeTab.marketplace != nil else { return false }
                return model.listings.contains(where: { $0.id == id })
            },
            set: { if !$0 { quickEditListingID = nil } }
        )
    }

    private var sheetListErrorShown: Binding<Bool> {
        Binding(get: { sheetListError != nil }, set: { if !$0 { sheetListError = nil } })
    }

    private var deleteTitle: String {
        "Delete \"\(deleting?.displayTitle ?? "")\"?"
    }

    /// The selection in the order the list shows it.
    private func ordered(_ rows: [ConversationSummary]) -> [String] {
        rows.map(\.id).filter(selected.contains)
    }

    private func finishBulk() {
        selecting = false
        selected = []
        // Prices or listings changed: the next markdown review is read again.
        model.forgetMarkdownReview()
        Task { await model.reload() }
    }

    private func left(_ ids: Set<String>) {
        for id in ids.intersection(created) {
            created.remove(id)
            Task { await model.discardIfUntouched(id) }
        }
    }

    /// Like the web: one tap makes an untitled draft and opens it. The
    /// seller adds photos there and generation writes the title.
    private func newListing() {
        guard !creatingListing else { return }
        creatingListing = true
        Task {
            defer { creatingListing = false }
            if let listing = await model.createListing() {
                created.insert(listing.id)
                show(listing)
            }
        }
    }
}

/// Its own view so a redraw of the list (a selection tap) does not recount
/// the marketplace facets over the whole inventory.
private struct InventoryFilterMenu: View {
    let model: InventoryModel
    let search: String

    var body: some View {
        let source = model.facetSource(search: search)
        let options = model.marketplaceOptions()
        let notListedOptions = model.notListedMarketplaceOptions()
        let counts = InventoryQuery.marketplaceCounts(source, options: options, notListed: false)
        let notListedCounts = InventoryQuery.marketplaceCounts(source, options: notListedOptions, notListed: true)
        return Menu {
            Section {
                Button { model.filters.favorites.toggle() } label: {
                    CheckedLabel(title: "Favorites  \(source.filter(\.favorite).count)", on: model.filters.favorites)
                }
                .accessibilityAddTraits(model.filters.favorites ? .isSelected : [])
            }
            Section("Listed on") {
                // Checkmarked rows, not switches: a Toggle in a menu drew with
                // blank gaps and pushed the last marketplace off screen.
                ForEach(options, id: \.self) { id in
                    let on = model.filters.marketplaces.contains(id)
                    Button { model.toggleMarketplace(id) } label: {
                        CheckedLabel(title: "\(Marketplaces.name(id))  \(counts[id] ?? 0)", on: on)
                    }
                    .accessibilityLabel("Listed on \(Marketplaces.name(id)), \(counts[id] ?? 0)")
                    .accessibilityAddTraits(on ? .isSelected : [])
                }
                if options.isEmpty {
                    Text("No listing is live on a marketplace yet")
                }
            }
            Section("Not listed on") {
                Button { model.toggleNotListedAnywhere() } label: {
                    CheckedLabel(title: "Anywhere  \(InventoryQuery.notListedCount(source))", on: model.filters.notListed)
                }
                .accessibilityLabel("Not listed anywhere, \(InventoryQuery.notListedCount(source))")
                .accessibilityAddTraits(model.filters.notListed ? .isSelected : [])
                ForEach(notListedOptions, id: \.self) { id in
                    let on = model.filters.notListedMarketplaces.contains(id)
                    Button { model.toggleNotListedMarketplace(id) } label: {
                        CheckedLabel(title: "\(Marketplaces.name(id))  \(notListedCounts[id] ?? 0)", on: on)
                    }
                    .accessibilityLabel("Not listed on \(Marketplaces.name(id)), \(notListedCounts[id] ?? 0)")
                    .accessibilityAddTraits(on ? .isSelected : [])
                }
            }
            Section {
                let needsAction = InventoryQuery.needsActionCount(source)
                Button { model.filters.needsAction.toggle() } label: {
                    CheckedLabel(title: "Needs action  \(needsAction)", on: model.filters.needsAction)
                }
                .accessibilityAddTraits(model.filters.needsAction ? .isSelected : [])
                let inactive = source.filter { !$0.inactiveMarketplaces.isEmpty }.count
                if inactive > 0 || model.filters.inactive {
                    Button { model.filters.inactive.toggle() } label: {
                        CheckedLabel(title: "Inactive  \(inactive)", on: model.filters.inactive)
                    }
                    .accessibilityAddTraits(model.filters.inactive ? .isSelected : [])
                }
                let drifted = source.filter { !$0.priceDrift.isEmpty }.count
                if drifted > 0 || model.filters.priceDrift {
                    Button { model.filters.priceDrift.toggle() } label: {
                        CheckedLabel(title: "Price inconsistency  \(drifted)", on: model.filters.priceDrift)
                    }
                    .accessibilityAddTraits(model.filters.priceDrift ? .isSelected : [])
                }
            }
            let labels = InventoryQuery.labelOptions(source)
            if !labels.isEmpty {
                Section("Labels · include ✓ or exclude ✗") {
                    ForEach(labels, id: \.self) { label in
                        let state = model.filters.labelState(label)
                        Button { model.filters.cycleLabel(label) } label: {
                            switch state {
                            case .include: Label(label, systemImage: "checkmark")
                            case .exclude: Label(label, systemImage: "xmark")
                            case .none: Text(label)
                            }
                        }
                        .accessibilityLabel("\(label): \(state == .include ? "included" : state == .exclude ? "excluded" : "not filtered")")
                    }
                }
            }
            if model.filters.activeCount > 0 {
                Button("Clear filters", role: .destructive) {
                    model.filters.favorites = false
                    model.filters.marketplaces = []
                    model.filters.notListedMarketplaces = []
                    model.filters.notListed = false
                    model.filters.needsAction = false
                    model.filters.labels = []
                    model.filters.excludeLabels = []
                    model.filters.inactive = false
                    model.filters.priceDrift = false
                }
            }
        } label: {
            Label(model.filters.activeCount > 0 ? "Filters (\(model.filters.activeCount))" : "Filters",
                  systemImage: model.filters.activeCount > 0
                      ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle")
        }
        .menuActionDismissBehavior(.disabled)
        .frame(minWidth: 44, minHeight: 44)
        .accessibilityLabel(model.filters.activeCount > 0 ? "Filters, \(model.filters.activeCount) on" : "Filters")
    }
}

/// A menu row with a checkmark when it is on, as a menu shows a picked option.
private struct CheckedLabel: View {
    let title: String
    let on: Bool

    var body: some View {
        if on { Label(title, systemImage: "checkmark") } else { Text(title) }
    }
}

/// Top-level Inventory view switcher: Overview plus one tab per enabled marketplace.
private struct MarketplaceTabsBar: View {
    let marketplaces: [String]
    @Binding var selection: InventorySheetTab

    private var tabs: [InventorySheetTab] {
        [.overview] + marketplaces.map { .marketplace($0) }
    }

    var body: some View {
        if !marketplaces.isEmpty {
            ScrollView(.horizontal) {
                if #available(iOS 26, *) {
                    GlassEffectContainer(spacing: 8) {
                        pills
                    }
                } else {
                    pills
                }
            }
            .scrollIndicators(.hidden)
            .contentMargins(.horizontal, 16, for: .scrollContent)
            .padding(.top, 6)
            .padding(.bottom, 2)
        }
    }

    private var pills: some View {
        HStack(spacing: 8) {
            ForEach(tabs) { tab in
                let isSelected = selection == tab
                Button {
                    selection = tab
                } label: {
                    HStack(spacing: 6) {
                        if let market = tab.marketplace {
                            MarketplaceLogo(id: market, size: 15)
                                .accessibilityHidden(true)
                        }
                        Text(tab.label).lineLimit(1)
                    }
                    .font(.subheadline.weight(.medium))
                    .padding(.horizontal, 10)
                    .frame(minHeight: 32)
                    .fixedSize(horizontal: true, vertical: false)
                }
                .modifier(StatusPillStyle(selected: isSelected))
                .controlSize(.small)
                .frame(minHeight: 44)
                .accessibilityLabel(tab.label)
                .accessibilityAddTraits(isSelected ? .isSelected : [])
            }
        }
    }
}

/// Phone scan row for one listing on a marketplace tab.
/// Mirrors web `MarketplaceSheetPhoneRow`: compact 48pt cover, title, per-marketplace
/// price, single-line alert/meta summary, and trailing List CTA or status pill.
private struct MarketplaceScanRow: View {
    let api: AnteroomAPI
    let listing: ConversationSummary
    let marketplace: String
    let status: MarketplaceSheetStatus
    let summary: MarketplaceScanSummary
    let priceLabel: String?
    let canList: Bool
    let isListingInFlight: Bool
    let isLoadingSheet: Bool
    let selecting: Bool
    let onTap: () -> Void
    let onList: () -> Void

    @Environment(AppearanceModel.self) private var appearance
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    private var name: String {
        if appearance.listingNames == .sku,
           let sku = listing.sku?.trimmingCharacters(in: .whitespaces), !sku.isEmpty {
            return sku
        }
        return listing.displayTitle
    }

    var body: some View {
        HStack(spacing: 12) {
            if selecting {
                rowMain
            } else {
                Button(action: onTap) {
                    rowMain.contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityHint("Opens \(Marketplaces.name(marketplace)) Quick Edit")
            }

            if !selecting {
                trailingAction
            }
        }
        .padding(.vertical, 10)
        .frame(minHeight: 68)
    }

    private var rowMain: some View {
        HStack(spacing: 12) {
            Group {
                if let cover = listing.coverPhotoID {
                    RemotePhoto(api: api, photoID: cover, maxPixels: 144, version: listing.coverPhotoVersion, urgent: false)
                } else {
                    Image(systemName: "photo")
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .background(WorkspaceStyle.surface)
                }
            }
            .frame(width: 48, height: 48)
            .clipped()
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(WorkspaceStyle.border, lineWidth: 1))
            .opacity(listing.settledAt == nil ? 1 : 0.55)
            .accessibilityHidden(true)

            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(name)
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(.primary)
                        .lineLimit(dynamicTypeSize.isAccessibilitySize ? 3 : 1)
                    Spacer(minLength: 4)
                    if let priceLabel {
                        Text(priceLabel)
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(.primary)
                            .monospacedDigit()
                            .lineLimit(1)
                    }
                }

                subtitleLine
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    @ViewBuilder
    private var subtitleLine: some View {
        if let alert = summary.alert {
            HStack(spacing: 4) {
                Text(alert)
                    .foregroundStyle(summary.alertIsError ? WorkspaceStyle.destructive : WorkspaceStyle.warning)
                    .fontWeight(.medium)
                if !summary.meta.isEmpty {
                    Text("· \(summary.meta)")
                        .foregroundStyle(WorkspaceStyle.mutedText)
                }
            }
            .font(.caption)
            .lineLimit(dynamicTypeSize.isAccessibilitySize ? 3 : 1)
        } else if !summary.meta.isEmpty {
            Text(summary.meta)
                .font(.caption)
                .foregroundStyle(WorkspaceStyle.mutedText)
                .lineLimit(dynamicTypeSize.isAccessibilitySize ? 3 : 1)
        } else if summary.needsLoad {
            Text("Tap to load \(Marketplaces.name(marketplace)) form")
                .font(.caption)
                .foregroundStyle(WorkspaceStyle.mutedText)
                .lineLimit(1)
        } else if isLoadingSheet {
            Text("Checking \(Marketplaces.name(marketplace))…")
                .font(.caption)
                .foregroundStyle(WorkspaceStyle.mutedText)
                .lineLimit(1)
        }
    }

    @ViewBuilder
    private var trailingAction: some View {
        if canList {
            Button(action: onList) {
                if isListingInFlight {
                    ProgressView()
                        .controlSize(.small)
                        .frame(minWidth: 44, minHeight: 32)
                } else {
                    Text("List")
                        .font(.subheadline.weight(.semibold))
                        .padding(.horizontal, 12)
                        .frame(minHeight: 32)
                }
            }
            .workspaceProminentButton()
            .controlSize(.small)
            .frame(minHeight: 44)
            .disabled(isListingInFlight)
            .accessibilityLabel("List \(name) on \(Marketplaces.name(marketplace))")
        } else if isLoadingSheet && status.kind == .notListed {
            ProgressView()
                .controlSize(.small)
                .frame(minWidth: 44, minHeight: 44)
        } else {
            SheetStatusPill(status: status)
        }
    }
}

/// Draft / Active / Sold, with counts.
private struct StatusTabs: View {
    let tabs: [StatusTab]
    let counts: [StatusTab: Int]
    @Binding var selection: StatusTab

    var body: some View {
        ScrollView(.horizontal) {
            if #available(iOS 26, *) {
                GlassEffectContainer(spacing: 8) {
                    pills
                }
            } else {
                pills
            }
        }
        .scrollIndicators(.hidden)
        .contentMargins(.horizontal, 16, for: .scrollContent)
        .padding(.vertical, 6)
    }

    private var pills: some View {
        HStack(spacing: 8) {
            ForEach(tabs) { tab in
                let count = counts[tab] ?? 0
                let isSelected = selection == tab
                Button {
                    selection = tab
                } label: {
                    HStack(spacing: 4) {
                        Text(tab.label).lineLimit(1)
                        Text(InventoryQuery.compactCount(count)).opacity(0.7).monospacedDigit()
                    }
                    .font(.subheadline.weight(.medium))
                    .padding(.horizontal, 8)
                    .frame(minHeight: 32)
                    .fixedSize(horizontal: true, vertical: false)
                }
                .modifier(StatusPillStyle(selected: isSelected))
                .controlSize(.small)
                .frame(minHeight: 44)
                .accessibilityLabel("\(tab.label), \(count) \(count == 1 ? "listing" : "listings")")
                .accessibilityAddTraits(isSelected ? .isSelected : [])
            }
        }
    }
}

private struct StatusPillStyle: ViewModifier {
    let selected: Bool

    @ViewBuilder
    func body(content: Content) -> some View {
        if #available(iOS 26, *) {
            if selected {
                content.buttonStyle(.glassProminent).buttonBorderShape(.capsule)
            } else {
                content.buttonStyle(.glass).buttonBorderShape(.capsule)
            }
        } else {
            content
                .buttonStyle(.plain)
                .foregroundStyle(selected ? Color.primary : Color.secondary)
                .background(selected ? WorkspaceStyle.selected : WorkspaceStyle.surface, in: Capsule())
        }
    }
}

struct ListingRow: View {
    let api: AnteroomAPI
    let listing: ConversationSummary
    var hint: String?
    var selling: [String] = []
    @Environment(AppearanceModel.self) private var appearance

    var body: some View {
        ListingRowContent(listing: listing, bySKU: appearance.listingNames == .sku, hint: hint, selling: selling) {
            if let cover = listing.coverPhotoID {
                RemotePhoto(api: api, photoID: cover, maxPixels: 192, version: listing.coverPhotoVersion, urgent: false)
            } else {
                Image(systemName: "photo")
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(WorkspaceStyle.surface)
            }
        }
    }
}

/// The web's listing row (sidebar/ListingRow.tsx): cover, one-line name, the
/// lifecycle dot and word, then a logo for each marketplace it is listed on.
struct ListingRowContent<Thumbnail: View>: View {
    let listing: ConversationSummary
    var bySKU = false
    var hint: String?
    /// The marketplaces the seller sells on; the logos show only these.
    var selling: [String] = []
    let thumbnail: Thumbnail
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    init(listing: ConversationSummary, bySKU: Bool = false, hint: String? = nil, selling: [String] = [],
         @ViewBuilder thumbnail: () -> Thumbnail) {
        self.listing = listing
        self.bySKU = bySKU
        self.hint = hint
        self.selling = selling
        self.thumbnail = thumbnail()
    }

    /// Settings → General → Listing names; a listing without a SKU keeps its title.
    private var name: String {
        if bySKU, let sku = listing.sku?.trimmingCharacters(in: .whitespaces), !sku.isEmpty { return sku }
        return listing.displayTitle
    }

    var body: some View {
        HStack(spacing: 16) {
            thumbnail
                .frame(width: 64, height: 64)
                .clipped()
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(WorkspaceStyle.border, lineWidth: 1))
                .opacity(listing.settledAt == nil ? 1 : 0.55)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                // At accessibility sizes the name wraps and the status stacks, rather than truncating.
                Text(name).font(.body.weight(.medium)).lineLimit(dynamicTypeSize.isAccessibilitySize ? 3 : 1)
                let statusLayout = dynamicTypeSize.isAccessibilitySize
                    ? AnyLayout(VStackLayout(alignment: .leading, spacing: 4)) : AnyLayout(HStackLayout(spacing: 8))
                statusLayout {
                    HStack(spacing: 6) {
                        if listing.favorite {
                            Image(systemName: "star.fill")
                                .imageScale(.small)
                                .foregroundStyle(.primary)
                                .accessibilityLabel("Favorite")
                        }
                        Circle().fill(statusColor).frame(width: 6, height: 6).accessibilityHidden(true)
                        Text(listing.statusLabel)
                            .foregroundStyle(listing.inventoryStatus == "failed" ? WorkspaceStyle.destructive : WorkspaceStyle.mutedText)
                    }
                    if listing.status == "sold", !listing.missingSaleData.isEmpty {
                        Text("Missing sale data")
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(WorkspaceStyle.warning)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(WorkspaceStyle.warning.opacity(0.14), in: Capsule())
                            .accessibilityLabel("Missing sale data: \(listing.missingSaleData.joined(separator: ", "))")
                    }
                    if !listing.priceDrift.isEmpty {
                        Text("Price inconsistency")
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(WorkspaceStyle.warning)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(WorkspaceStyle.warning.opacity(0.14), in: Capsule())
                            .accessibilityLabel("Price inconsistency: "
                                + listing.priceDrift.map { Marketplaces.name($0.marketplace) }.joined(separator: ", "))
                    }
                    if listing.status != "sold", !listing.inactiveMarketplaces.isEmpty {
                        Text("Inactive")
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(WorkspaceStyle.mutedText)
                            .accessibilityLabel("Inactive on "
                                + listing.inactiveMarketplaces.map(Marketplaces.name).joined(separator: ", "))
                    }
                    if let hint {
                        Text("· \(hint)").foregroundStyle(WorkspaceStyle.mutedText).lineLimit(1)
                    }
                }
                .font(.subheadline)
                if let publishAt = ServerDate.parse(listing.scheduledPublishAt) {
                    ScheduledDraftLabel(publishAt: publishAt)
                }
                let logos = listing.rowLogos(selling: selling)
                if !logos.isEmpty {
                    let liveNames = logos.filter { !$0.sold }.map { Marketplaces.name($0.marketplace) }
                    let soldNames = logos.filter(\.sold).map { Marketplaces.name($0.marketplace) }
                    let logoLabel = [
                        liveNames.isEmpty ? nil : "Listed on " + liveNames.joined(separator: ", "),
                        soldNames.isEmpty ? nil : "Sold on " + soldNames.joined(separator: ", "),
                    ].compactMap { $0 }.joined(separator: "; ")
                    HStack(spacing: 8) {
                        ForEach(logos, id: \.marketplace) { logo in
                            MarketplaceLogo(id: logo.marketplace).opacity(logo.sold ? 0.55 : 1)
                        }
                    }
                    .padding(.top, 4)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(logoLabel)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.vertical, 12)
        .frame(minHeight: 96)
        .accessibilityElement(children: .combine)
    }

    /// The web's status dots (ListingBits.tsx): the word stays muted.
    private var statusColor: Color {
        switch listing.inventoryStatus {
        case "draft", "inactive": WorkspaceStyle.mutedText
        case "in_progress", "listing": WorkspaceStyle.info
        case "active": WorkspaceStyle.success
        case "sold": WorkspaceStyle.accent
        case "failed": WorkspaceStyle.destructive
        default: WorkspaceStyle.mutedText
        }
    }
}

/// The web's marketplace logo (MarketplaceLogo.tsx), from the same artwork; a
/// marketplace without one shows its initial.
struct MarketplaceLogo: View {
    let id: String
    var size: CGFloat = 20

    var body: some View {
        Group {
            if UIImage(named: "Marketplaces/\(id)") != nil {
                Image("Marketplaces/\(id)").resizable().scaledToFit().padding(1)
            } else {
                Text(Marketplaces.name(id).prefix(1).uppercased())
                    .font(.system(size: size * 0.6, weight: .semibold))
                    .foregroundStyle(WorkspaceStyle.mutedText)
            }
        }
        .frame(width: size, height: size)
        .accessibilityLabel(Marketplaces.name(id))
    }
}

private enum BulkAction: Identifiable {
    case edit([String]), delete([String]), copy([String]), markdown([String]), regenerate([String])

    var id: String {
        switch self {
        case .edit(let ids): "edit-" + ids.joined(separator: ",")
        case .delete(let ids): "delete-" + ids.joined(separator: ",")
        case .copy(let ids): "copy-" + ids.joined(separator: ",")
        case .markdown(let ids): "markdown-" + ids.joined(separator: ",")
        case .regenerate(let ids): "regenerate-" + ids.joined(separator: ",")
        }
    }
}

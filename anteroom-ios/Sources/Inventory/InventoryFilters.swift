import Foundation

/// The desktop inventory's tabs, filters and sorts (`inventoryFilters.ts`,
/// `sidebar/listingStatus.ts`), over the hosted listing rows.

enum ListingSort: String, CaseIterable, Identifiable, Sendable {
    case recent
    case createdDesc = "created_desc"
    case createdAsc = "created_asc"
    case modifiedDesc = "modified_desc"
    case modifiedAsc = "modified_asc"
    case titleAsc = "title_asc"
    case titleDesc = "title_desc"
    case priceDesc = "price_desc"
    case priceAsc = "price_asc"
    case skuAsc = "sku_asc"
    case skuDesc = "sku_desc"
    case stalest
    case freshest
    case soldDesc = "sold_desc"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .recent: "Recent activity"
        case .createdDesc: "Date Created (Newest)"
        case .createdAsc: "Date Created (Oldest)"
        case .modifiedDesc: "Date Modified (Newest)"
        case .modifiedAsc: "Date Modified (Oldest)"
        case .titleAsc: "Alphabetical (A-Z)"
        case .titleDesc: "Alphabetical (Z-A)"
        case .priceDesc: "Price (Highest)"
        case .priceAsc: "Price (Lowest)"
        case .skuAsc: "SKU (A-Z)"
        case .skuDesc: "SKU (Z-A)"
        case .stalest: "Stalest (Listed longest ago)"
        case .freshest: "Freshest (Listed most recently)"
        case .soldDesc: "Date Sold (Newest)"
        }
    }
}

/// The Sort menu in two parts, as Files and Mail do: what to sort by, then
/// which way. Each sort belongs to one field; fields with one way have no Order.
extension ListingSort {
    enum Field: String, CaseIterable, Identifiable, Sendable {
        case recent, created, modified, title, price, sku, listed, sold

        var id: String { rawValue }

        var label: String {
            switch self {
            case .recent: "Recent activity"
            case .created: "Date created"
            case .modified: "Date modified"
            case .title: "Title"
            case .price: "Price"
            case .sku: "SKU"
            case .listed: "Date listed"
            case .sold: "Date sold"
            }
        }

        /// Its sorts, each with the Order menu's words for it, the default first.
        var orders: [(sort: ListingSort, label: String)] {
            switch self {
            case .recent: [(.recent, "Newest first")]
            case .created: [(.createdDesc, "Newest first"), (.createdAsc, "Oldest first")]
            case .modified: [(.modifiedDesc, "Newest first"), (.modifiedAsc, "Oldest first")]
            case .title: [(.titleAsc, "A to Z"), (.titleDesc, "Z to A")]
            case .price: [(.priceDesc, "Highest first"), (.priceAsc, "Lowest first")]
            case .sku: [(.skuAsc, "A to Z"), (.skuDesc, "Z to A")]
            case .listed: [(.freshest, "Newest first"), (.stalest, "Oldest first")]
            case .sold: [(.soldDesc, "Newest first")]
            }
        }
    }

    var field: Field { Field.allCases.first { $0.orders.contains { $0.sort == self } } ?? .recent }

    /// The same order on another field: Oldest first stays oldest first.
    func switching(to field: Field) -> ListingSort {
        let index = self.field.orders.firstIndex { $0.sort == self } ?? 0
        return field.orders[min(index, field.orders.count - 1)].sort
    }
}

enum StatusTab: String, CaseIterable, Identifiable, Sendable {
    /// One tab per lifecycle state, as on the web: every listing sits under exactly one.
    case draft, active, sold

    var id: String { rawValue }
    var label: String { rawValue.capitalized }
}

struct InventoryFilters: Equatable, Sendable {
    var status: StatusTab = .active
    /// Only the listings the seller starred.
    var favorites = false
    /// Marketplaces the listing must be on (any selected marketplace matches).
    var marketplaces: [String] = []
    /// Marketplaces the listing must be missing from (must be absent from ALL selected).
    var notListedMarketplaces: [String] = []
    /// Keep only listings no marketplace carries.
    var notListed = false
    /// Keep only listings that failed to list/update on a marketplace or have a failed status.
    var needsAction = false
    /// Labels a listing must wear one of (✓), and labels it must not wear (✗), as on the web.
    var labels: [String] = []
    var excludeLabels: [String] = []
    /// Still up somewhere but not for sale there.
    var inactive = false
    /// Marketplace prices that drifted from the seller's pricing rules.
    var priceDrift = false
    var sort: ListingSort = .recent

    /// Only sold listings have a sale date, so sorting by it opens the Sold
    /// tab; every other sort keeps the current tab, as on the desktop.
    mutating func choose(_ sort: ListingSort) {
        self.sort = sort
        if sort == .soldDesc { status = .sold }
    }

    /// The status tab shows itself, so this counts only the menu filters.
    var activeCount: Int {
        marketplaces.count + notListedMarketplaces.count + (notListed ? 1 : 0) + (needsAction ? 1 : 0)
            + labels.count + excludeLabels.count
            + (inactive ? 1 : 0) + (priceDrift ? 1 : 0) + (favorites ? 1 : 0)
    }

    mutating func toggleMarketplace(_ id: String) {
        if let index = marketplaces.firstIndex(of: id) {
            marketplaces.remove(at: index)
        } else {
            marketplaces.append(id)
            notListedMarketplaces.removeAll { $0 == id }
            notListed = false
        }
    }

    mutating func toggleNotListedMarketplace(_ id: String) {
        if let index = notListedMarketplaces.firstIndex(of: id) {
            notListedMarketplaces.remove(at: index)
        } else {
            notListedMarketplaces.append(id)
            marketplaces.removeAll { $0 == id }
            notListed = false
        }
    }

    mutating func toggleNotListedAnywhere() {
        if notListed {
            notListed = false
        } else {
            notListed = true
            marketplaces = []
            notListedMarketplaces = []
        }
    }

    enum LabelState: Equatable, Sendable { case none, include, exclude }

    func labelState(_ label: String) -> LabelState {
        let key = label.lowercased()
        if labels.contains(where: { $0.lowercased() == key }) { return .include }
        return excludeLabels.contains(where: { $0.lowercased() == key }) ? .exclude : .none
    }

    /// One tap moves a label from off, to included, to excluded, and back off.
    mutating func cycleLabel(_ label: String) {
        let state = labelState(label)
        let key = label.lowercased()
        labels.removeAll { $0.lowercased() == key }
        excludeLabels.removeAll { $0.lowercased() == key }
        switch state {
        case .none: labels.append(label)
        case .include: excludeLabels.append(label)
        case .exclude: break
        }
    }
}

enum Marketplaces {
    /// The web editor's order (editorTabs.ts), used for every marketplace list on the phone.
    static let order = ["ebay", "poshmark", "mercari", "depop", "etsy", "facebook", "shopify",
                        "whatnot", "vestiaire"]
    static let names = ["ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark",
                        "mercari": "Mercari", "depop": "Depop", "facebook": "Facebook", "shopify": "Shopify",
                        "whatnot": "Whatnot",
                        "vestiaire": "Vestiaire Collective", "other": "Other / in person"]

    static func name(_ id: String) -> String {
        names[id] ?? (id.prefix(1).uppercased() + id.dropFirst())
    }

    static func sorted(_ ids: some Sequence<String>) -> [String] {
        ids.sorted { (order.firstIndex(of: $0) ?? order.count, $0) < (order.firstIndex(of: $1) ?? order.count, $1) }
    }
}

/// One marketplace's status on an inventory row, as the desktop table's cell reads it.
struct MarketplaceBadge: Hashable, Sendable {
    enum Tone: Hashable, Sendable { case good, attention, problem, neutral }

    let marketplace: String
    let label: String
    let tone: Tone
    let url: URL?
    /// The fields still needed, by name, when the label counts them from the server.
    var detail: String? = nil
    /// The live listing's price there, when known. Only a listed badge has one.
    var price: Double?
    /// The price is known and is not the item's own: a marketplace price the seller set, or one the marketplace changed.
    var priceDiffers = false

    /// Nil when there is nothing to say: not listed there and nothing missing.
    /// The same rules as the desktop table's cell (inventoryTable.ts): Anteroom's
    /// own record outranks the imported history, and a sale stands either way.
    init?(marketplace: String, record: DirectRecord?, missing: [MissingField] = [], basePrice: Double? = nil,
          imported: Bool = false, removed: Bool = false, sold: Bool = false, importedURL: String? = nil) {
        self.marketplace = marketplace
        let needs = missing.isEmpty ? nil : needsText(missing.count)
        let live = ["published", "pending_review"].contains(record?.state ?? "")
        let busy = ["saving", "publishing", "updating"].contains(record?.state ?? "")
        let importedLive = imported && !removed && !busy
        url = sold || live || importedLive ? (record?.listingURL ?? importedURL).flatMap(URL.init(string:)) : nil
        if sold {
            (label, tone) = ("Sold", .neutral)
            return
        }
        switch record?.state {
        case "published", "pending_review":
            // Still up but not for sale: neither sold nor delisted, and still live for every action.
            label = record?.inactive == true ? "Inactive" : record?.state == "pending_review" ? "In review" : "Listed"
            tone = record?.inactive == true ? .neutral : .good
            price = record?.price
            if let price, let basePrice {
                priceDiffers = (price * 100).rounded() != (basePrice * 100).rounded()
            }
            return
        case "saving", "publishing", "updating":
            (label, tone) = ("Working", .neutral)
            return
        default:
            break
        }
        if importedLive {
            (label, tone) = ("Listed", .good)
            return
        }
        // The server's count already holds the rejected fields; before it arrives, the record's own.
        if !missing.isEmpty { detail = missingNames(missing) }
        if let record, record.failed {
            if let needs { (label, tone) = (needs, .attention) }
            else if record.fields > 0 { (label, tone) = (needsText(record.fields), .attention) }
            else { (label, tone) = ("Failed", .problem) }
            return
        }
        switch record?.state {
        case "unknown":
            (label, tone) = ("Checking", .neutral)
        case "draft":
            (label, tone) = (needs ?? "Draft", needs == nil ? .neutral : .attention)
        case _ where removed:
            (label, tone) = ("Delisted", .neutral)
        default:
            guard let needs else { return nil }
            (label, tone) = (needs, .attention)
        }
    }
}

extension ConversationSummary {
    /// The imported history keys Vestiaire's API integration separately; it is one marketplace.
    private static func canonical(_ id: String) -> String { id == "vestiaireApi" ? "vestiaire" : id }

    private var importedMarketplaces: Set<String> { Set(vendooMarketplaces.map(Self.canonical)) }
    private var removed: Set<String> { Set(removedMarketplaces.map(Self.canonical)) }
    private var soldOn: Set<String> { Set(soldMarketplaces.map(Self.canonical)) }

    /// Each marketplace with something to say, in marketplace order: Anteroom's
    /// records, fields still needed, the imported history, sales and delists.
    func marketplaceBadges(missing: [String: [MissingField]] = [:]) -> [MarketplaceBadge] {
        let records = directRecords
        let sold = Set(vendooSoldDates.keys.map(Self.canonical)).union(soldOn)
        let ids = Set(records.keys).union(missing.filter { !$0.value.isEmpty }.keys)
            .union(importedMarketplaces).union(removed).union(sold)
            .subtracting(Self.hiddenImported)
        return Marketplaces.sorted(ids).compactMap { id in
            MarketplaceBadge(marketplace: id, record: records[id], missing: missing[id] ?? [], basePrice: price,
                             imported: importedMarketplaces.contains(id), removed: removed.contains(id),
                             sold: sold.contains(id), importedURL: vendooListingURLs[id])
        }
    }

    /// The row's logo strip, as the web's (sidebar/ListingRow.tsx): each
    /// marketplace it is listed or sold on, of those the seller sells on
    /// (Settings → Marketplaces; none chosen shows all). A sale shows dimmed.
    func rowLogos(selling: [String] = []) -> [(marketplace: String, sold: Bool)] {
        marketplaceBadges().compactMap { badge in
            if !selling.isEmpty, !selling.contains(badge.marketplace) { return nil }
            if badge.tone == .good || badge.label == "Inactive" { return (badge.marketplace, false) }
            return badge.label == "Sold" ? (badge.marketplace, true) : nil
        }
    }

    /// Where the listing is live: the imported history plus Anteroom's own
    /// publishes, less what Anteroom delisted or recorded as sold.
    var liveMarketplaces: [String] {
        var seen = Set<String>()
        let imported = vendooMarketplaces.map(Self.canonical).filter { !removed.contains($0) }
        let direct = directMarketplaces.map(Self.canonical)
        return (imported + direct).filter { !soldOn.contains($0) && seen.insert($0).inserted }
    }

    /// Marketplaces the listing carries for inventory filters: live there, or
    /// sold there. A sold listing is not live, but the Sold tab still filters by
    /// where it sold, and a sold item has nothing left to list there.
    var filterMarketplaces: [String] {
        var seen = Set<String>()
        return (liveMarketplaces + soldMarketplaces.map(Self.canonical))
            .filter { !Self.hiddenImported.contains($0) && seen.insert($0).inserted }
    }

    /// The marketplaces Anteroom can delist. The imported history also names
    /// others it cannot reach (Sellwild, Facebook), which do not keep a
    /// delisted item live.
    private static let delistable: Set<String> = ["ebay", "etsy", "poshmark", "mercari", "depop"]
    /// Vendoo history can name these; Anteroom cannot list or delist them, so
    /// the inventory never badges or filters by them.
    private static let hiddenImported: Set<String> = ["sellwild"]

    /// A listing Anteroom published reads Active even if it was a draft, and one
    /// Anteroom delisted from every marketplace it can reach reads Inactive,
    /// under Drafts; a sale and a send in progress keep their own labels.
    var inventoryStatus: String {
        let status = self.status
        if status == "sold" || status == "listing" { return status }
        if !directMarketplaces.isEmpty, ["draft", "in_progress", "failed"].contains(status) { return "active" }
        if status == "active" || status == "draft", !removed.isEmpty,
           !liveMarketplaces.contains(where: Self.delistable.contains) { return "inactive" }
        return status
    }

    /// True when the listing is currently live on at least one marketplace.
    var hasLiveListing: Bool {
        let importedSold = Set(vendooSoldDates.keys.map(Self.canonical))
        let live = liveMarketplaces.filter { !importedSold.contains($0) }
        guard !live.isEmpty else { return false }
        if !removed.isEmpty, !live.contains(where: Self.delistable.contains) { return false }
        return true
    }

    /// Every listing has a tab: live items stay under Active even while a send
    /// or other job is running (keeping their Listing label); anything not live
    /// or sold files under Draft, where its row keeps its label.
    var statusTab: String {
        let current = inventoryStatus
        if current == "active" || current == "sold" { return current }
        if current == "listing", hasLiveListing { return "active" }
        return "draft"
    }
    var statusLabel: String { inventoryStatus.replacingOccurrences(of: "_", with: " ").capitalized }

    fileprivate var activeAnchor: Double {
        [updatedAt, unsettledAt, createdAt].map(Self.stamp).max() ?? 0
    }

    fileprivate var settledAnchor: Double {
        let settled = Self.stamp(settledAt)
        return settled > 0 ? settled : Self.stamp(updatedAt)
    }

    /// When the longest-standing live listing went up, as the server works it
    /// out (a relist starts its marketplace over). 0 when never listed.
    fileprivate var oldestLiveListed: Double { Self.stamp(oldestListedAt) }

    fileprivate static func stamp(_ value: String?) -> Double {
        ServerDate.parse(value)?.timeIntervalSince1970 ?? 0
    }
}

enum InventoryQuery {
    /// A draft made with New listing that the seller left without adding
    /// anything: no photos, no notes, no saved listing, no chat, and only the
    /// placeholder name. Leaving it removes it, so backing out leaves no trace.
    /// Coming back to the app reloads an inventory older than this.
    static let returnReloadAge: TimeInterval = 30

    static func isStale(loadedAt: Date?, now: Date) -> Bool {
        guard let loadedAt else { return true }
        return now.timeIntervalSince(loadedAt) >= returnReloadAge
    }

    /// A row generating, or saving, listing or updating on a marketplace, moves on as its job does.
    static func hasWorkInProgress(_ listings: [ConversationSummary]) -> Bool {
        listings.contains { listing in
            listing.status == "in_progress"
                || listing.directRecords.values.contains { ["saving", "publishing", "updating", "unknown"].contains($0.state) }
        }
    }

    /// Title and SKU, as the desktop search reads them.
    static func matchesSearch(_ listing: ConversationSummary, _ needle: String) -> Bool {
        guard !needle.isEmpty else { return true }
        return listing.displayTitle.lowercased().contains(needle) || (listing.sku ?? "").lowercased().contains(needle)
    }

    /// Search runs within the tab; the tab counts show where the matches are.
    static func inTab(_ listing: ConversationSummary, _ tab: StatusTab) -> Bool {
        listing.statusTab == tab.rawValue
    }

    static func matchesFilters(_ listing: ConversationSummary, _ filters: InventoryFilters) -> Bool {
        guard inTab(listing, filters.status) else { return false }
        if filters.favorites, !listing.favorite { return false }
        let own = Set(listing.vendooLabels.map { $0.lowercased() })
        if !filters.labels.isEmpty, !filters.labels.contains(where: { own.contains($0.lowercased()) }) { return false }
        if filters.excludeLabels.contains(where: { own.contains($0.lowercased()) }) { return false }
        if filters.inactive, listing.inactiveMarketplaces.isEmpty { return false }
        if filters.priceDrift, listing.priceDrift.isEmpty { return false }
        if filters.needsAction, !needsAction(listing) { return false }
        let listed = listing.filterMarketplaces
        if filters.notListed, !listed.isEmpty { return false }
        if !filters.marketplaces.isEmpty, !filters.marketplaces.contains(where: listed.contains) { return false }
        if !filters.notListedMarketplaces.isEmpty, filters.notListedMarketplaces.contains(where: listed.contains) { return false }
        return true
    }

    static func needsAction(_ listing: ConversationSummary) -> Bool {
        listing.status == "failed" || listing.directRecords.values.contains { $0.failed || $0.state == "unknown" }
    }

    static func needsActionCount(_ listings: [ConversationSummary]) -> Int {
        listings.filter(needsAction).count
    }

    /// Finished listings stay out of the working list; search and Sold still find them.
    static func visible(_ listing: ConversationSummary, tab: StatusTab, searching: Bool) -> Bool {
        listing.settledAt == nil || searching || tab == .sold
    }

    /// The rows the list shows: working listings by recent activity, then
    /// settled ones by when they settled, unless another sort replaces both.
    static func rows(_ listings: [ConversationSummary], search: String, filters: InventoryFilters) -> [ConversationSummary] {
        let needle = search.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let matching = listings
            .filter { matchesSearch($0, needle) && matchesFilters($0, filters) }
            .filter { visible($0, tab: filters.status, searching: !needle.isEmpty) }
            .map(SortKeys.init)
        let working = stableSorted(matching.filter { $0.listing.settledAt == nil }) { $0.active > $1.active }
        let settled = stableSorted(matching.filter { $0.listing.settledAt != nil }) {
            $0.settled != $1.settled ? $0.settled > $1.settled : $0.listing.id < $1.listing.id
        }
        return (sorted(working, filters.sort) + sorted(settled, filters.sort)).map(\.listing)
    }

    /// Tab counts over the searched inventory.
    static func counts(_ listings: [ConversationSummary], search: String) -> [StatusTab: Int] {
        let needle = search.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        var counts: [StatusTab: Int] = [:]
        for listing in listings where matchesSearch(listing, needle) {
            if let tab = StatusTab(rawValue: listing.statusTab), visible(listing, tab: tab, searching: !needle.isEmpty) {
                counts[tab, default: 0] += 1
            }
        }
        return counts
    }

    /// Settings order first, then any other marketplace the inventory uses. An
    /// unused marketplace is only offered when asking what is missing from it.
    static func marketplaceOptions(_ listings: [ConversationSummary], preferred: [String], includeUnused: Bool) -> [String] {
        let used = Set(listings.flatMap(\.filterMarketplaces))
        let ordered = includeUnused ? preferred : preferred.filter(used.contains)
        return ordered + Marketplaces.sorted(used.subtracting(preferred))
    }

    /// What each marketplace row would keep: listed there, or missing under Not listed.
    static func marketplaceCounts(_ listings: [ConversationSummary], options: [String], notListed: Bool) -> [String: Int] {
        var carried: [String: Int] = [:]
        for listing in listings {
            for id in Set(listing.filterMarketplaces) { carried[id, default: 0] += 1 }
        }
        guard notListed else { return carried }
        return Dictionary(uniqueKeysWithValues: options.map { ($0, listings.count - (carried[$0] ?? 0)) })
    }

    static func notListedCount(_ listings: [ConversationSummary]) -> Int {
        listings.filter { $0.filterMarketplaces.isEmpty }.count
    }

    static func compactCount(_ value: Int) -> String {
        guard value >= 1000 else { return String(max(0, value)) }
        let thousands = Double(value) / 1000
        if thousands >= 100 { return "\(Int(thousands.rounded()))k" }
        let text = String(format: "%.1f", thousands)
        return (text.hasSuffix(".0") ? String(text.dropLast(2)) : text) + "k"
    }

    /// A listing with the dates its sorts compare, parsed once. A sort compares
    /// thousands of pairs; parsing dates inside each comparison made every
    /// redraw of a large inventory take about a second.
    private struct SortKeys {
        let listing: ConversationSummary
        let active: Double
        let settled: Double
        let created: Double
        let modified: Double
        let oldestLive: Double
        let sold: Double

        init(_ listing: ConversationSummary) {
            self.listing = listing
            active = listing.activeAnchor
            settled = listing.settledAnchor
            created = ConversationSummary.stamp(listing.createdAt)
            modified = ConversationSummary.stamp(listing.updatedAt)
            oldestLive = listing.oldestLiveListed
            sold = ConversationSummary.stamp(listing.soldAt)
        }
    }

    private static func sorted(_ rows: [SortKeys], _ sort: ListingSort) -> [SortKeys] {
        guard let compare = comparison(sort) else { return rows }
        return stableSorted(rows) { compare($0, $1) < 0 }
    }

    private static func comparison(_ sort: ListingSort) -> ((SortKeys, SortKeys) -> Int)? {
        switch sort {
        case .recent: return nil
        case .createdDesc: return { sign($1.created - $0.created) }
        case .createdAsc: return { sign($0.created - $1.created) }
        case .modifiedDesc: return { sign($1.modified - $0.modified) }
        case .modifiedAsc: return { sign($0.modified - $1.modified) }
        case .titleAsc: return { byText($0.listing.displayTitle, $1.listing.displayTitle, 1) }
        case .titleDesc: return { byText($0.listing.displayTitle, $1.listing.displayTitle, -1) }
        case .priceDesc: return { byNumber($0.listing.price, $1.listing.price, -1) }
        case .priceAsc: return { byNumber($0.listing.price, $1.listing.price, 1) }
        case .skuAsc: return { byText($0.listing.sku, $1.listing.sku, 1) }
        case .skuDesc: return { byText($0.listing.sku, $1.listing.sku, -1) }
        // A listing that never went live has no staleness to compare, so it
        // sorts last either way rather than pretending to be the oldest.
        case .stalest: return { byNumber(nonZero($0.oldestLive), nonZero($1.oldestLive), 1) }
        case .freshest: return { byNumber(nonZero($0.oldestLive), nonZero($1.oldestLive), -1) }
        case .soldDesc: return { byNumber(nonZero($0.sold), nonZero($1.sold), -1) }
        }
    }

    private static func nonZero(_ value: Double) -> Double? { value > 0 ? value : nil }

    private static func sign(_ value: Double) -> Int { value < 0 ? -1 : value > 0 ? 1 : 0 }

    /// Empty values sort last in either direction, as on the desktop.
    private static func byText(_ left: String?, _ right: String?, _ direction: Int) -> Int {
        let a = left ?? "", b = right ?? ""
        if a.isEmpty != b.isEmpty { return a.isEmpty ? 1 : -1 }
        let order = a.compare(b, options: [.caseInsensitive, .diacriticInsensitive, .numeric])
        return (order == .orderedAscending ? -1 : order == .orderedDescending ? 1 : 0) * direction
    }

    private static func byNumber(_ left: Double?, _ right: Double?, _ direction: Int) -> Int {
        guard let a = left, let b = right else { return left == nil && right == nil ? 0 : left == nil ? 1 : -1 }
        return sign(a - b) * direction
    }

    private static func stableSorted(_ items: [SortKeys], by before: (SortKeys, SortKeys) -> Bool) -> [SortKeys] {
        items.enumerated().sorted { lhs, rhs in
            if before(lhs.element, rhs.element) { return true }
            if before(rhs.element, lhs.element) { return false }
            return lhs.offset < rhs.offset
        }.map(\.element)
    }
}

/// The last answer to one inventory query, kept until its inputs change, so a
/// redraw that changes none of them (a selection tap) does not filter and sort
/// the whole inventory again.
struct QueryMemo<Key: Equatable, Value> {
    private var last: (key: Key, value: Value)?

    mutating func value(for key: Key, _ compute: () -> Value) -> Value {
        if let last, last.key == key { return last.value }
        let value = compute()
        last = (key, value)
        return value
    }
}

extension InventoryQuery {
    /// Every label the inventory carries, deduplicated ignoring case, as the web lists them.
    static func labelOptions(_ listings: [ConversationSummary]) -> [String] {
        var seen: [String: String] = [:]
        for label in listings.flatMap(\.vendooLabels) where seen[label.lowercased()] == nil {
            seen[label.lowercased()] = label
        }
        return seen.values.sorted { $0.localizedCaseInsensitiveCompare($1) == .orderedAscending }
    }
}

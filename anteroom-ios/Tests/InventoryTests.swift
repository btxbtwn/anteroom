import Foundation

/// Inventory tabs/filters/sorts match the desktop rules, and an edit keeps
/// every listing value the phone does not show.
@main
struct InventoryTests {
    static func main() throws {
        let rows = try JSONDecoder().decode([ConversationSummary].self, from: Data(#"""
        [
          {"id":"a","title":"Blue shirt","status":"draft","created_at":"2026-10-01T10:00:00","updated_at":"2026-10-30T10:00:00.123456","sku":"B-2","price":12.5,"quantity":1,"direct_marketplaces":[],"cover_photo_url":"/api/photos/p1/thumb?size=192&v=abc"},
          {"id":"b","title":"Red bag","status":"draft","created_at":"2026-10-02T10:00:00","updated_at":"2026-10-29T10:00:00","sku":null,"price":40,"direct_marketplaces":["poshmark","ebay"]},
          {"id":"c","title":"Old coat","status":"sold","settled_at":"2026-10-20T10:00:00","created_at":"2026-09-01T10:00:00","updated_at":"2026-10-20T10:00:00","sku":"A-1","price":null,"direct_marketplaces":[]},
          {"id":"d","title":"","status":"failed","created_at":"2026-10-03T10:00:00","updated_at":"2026-10-31T10:00:00","sku":"b-10","price":5,"direct_marketplaces":[]},
          {"id":"e","title":"Green hat","status":"in_progress","created_at":"2026-10-04T10:00:00","updated_at":"2026-10-28T10:00:00","direct_marketplaces":[]}
        ]
        """#.utf8))

        // Status words: a draft live on a marketplace reads Active; in progress files under Draft.
        precondition(rows[1].inventoryStatus == "active")
        precondition(rows[4].statusTab == "draft" && rows[4].statusLabel == "In Progress")
        precondition(rows[0].coverPhotoID == "p1" && rows[1].coverPhotoID == nil)
        // The cover's version lets its thumbnail be kept; without one it is not.
        precondition(rows[0].coverPhotoVersion == "abc" && rows[1].coverPhotoVersion == nil)
        precondition(rows[3].displayTitle == "Untitled")

        // Draft, Active and Sold hold every listing exactly once; the app opens on Active.
        precondition(StatusTab.allCases == [.draft, .active, .sold])
        var filters = InventoryFilters()
        precondition(filters.status == .active)
        precondition(ids(InventoryQuery.rows(rows, search: "", filters: filters)) == ["b"])
        let counts = InventoryQuery.counts(rows, search: "")
        precondition(counts == [.draft: 3, .active: 1, .sold: 1])
        // Anything not live or sold is a draft: a failed send, a send in progress, a status this build does not know.
        precondition(rows[3].statusTab == "draft")
        let soldNow = ConversationSummary(id: "s", title: "Sold tee", status: "sold", createdAt: "", updatedAt: "")
        precondition(InventoryQuery.inTab(soldNow, .sold) && !InventoryQuery.inTab(soldNow, .active) && !InventoryQuery.inTab(soldNow, .draft))
        let sending = ConversationSummary(id: "l", title: "Sending", status: "listing", createdAt: "", updatedAt: "")
        let unknown = ConversationSummary(id: "u", title: "Unknown", status: "archived", createdAt: "", updatedAt: "")
        precondition(sending.statusTab == "draft" && unknown.statusTab == "draft")
        let everyTab = InventoryQuery.counts(rows + [sending, soldNow], search: "")
        precondition(everyTab == [.draft: 4, .active: 1, .sold: 2])
        precondition(everyTab.values.reduce(0, +) == rows.count + 2)
        filters.status = .draft
        precondition(ids(InventoryQuery.rows(rows, search: "", filters: filters)) == ["d", "a", "e"])
        filters.status = .sold
        precondition(ids(InventoryQuery.rows(rows, search: "", filters: filters)) == ["c"])
        // Search runs within the tab.
        precondition(ids(InventoryQuery.rows(rows, search: "coat", filters: filters)) == ["c"])
        filters.status = .draft
        precondition(ids(InventoryQuery.rows(rows, search: "b-1", filters: filters)) == ["d"])
        precondition(ids(InventoryQuery.rows(rows, search: "coat", filters: filters)).isEmpty)

        // Marketplace filter, multi-choice Not listed on (ALL semantics), Anywhere, and Needs action.
        filters.status = .active
        filters.marketplaces = ["ebay"]
        precondition(ids(InventoryQuery.rows(rows, search: "", filters: filters)) == ["b"])
        filters = InventoryFilters(status: .draft, notListed: true)
        precondition(ids(InventoryQuery.rows(rows, search: "", filters: filters)) == ["d", "a", "e"])
        let crossList = try JSONDecoder().decode([ConversationSummary].self, from: Data(#"""
        [
          {"id":"ep","title":"EP","status":"active","created_at":"2026-10-01T00:00:00","updated_at":"2026-10-01T00:00:00","direct_marketplaces":["ebay","poshmark"]},
          {"id":"epm","title":"EPM","status":"active","created_at":"2026-10-01T00:00:00","updated_at":"2026-10-01T00:00:00","direct_marketplaces":["ebay","poshmark","mercari"]},
          {"id":"epd","title":"EPD","status":"active","created_at":"2026-10-01T00:00:00","updated_at":"2026-10-01T00:00:00","direct_marketplaces":["ebay","poshmark","depop"],
           "direct_records":{"mercari":{"state":"not_saved","failed":true}}},
          {"id":"all","title":"All","status":"active","created_at":"2026-10-01T00:00:00","updated_at":"2026-10-01T00:00:00","direct_marketplaces":["ebay","poshmark","mercari","depop"]}
        ]
        """#.utf8))
        var multiNot = InventoryFilters()
        multiNot.toggleNotListedMarketplace("mercari")
        multiNot.toggleNotListedMarketplace("depop")
        precondition(ids(InventoryQuery.rows(crossList, search: "", filters: multiNot)) == ["ep"])
        multiNot.toggleMarketplace("ebay")
        precondition(ids(InventoryQuery.rows(crossList, search: "", filters: multiNot)) == ["ep"])
        precondition(multiNot.activeCount == 3)
        multiNot.toggleMarketplace("mercari")
        precondition(multiNot.notListedMarketplaces == ["depop"])
        let failedOnly = InventoryFilters(needsAction: true)
        precondition(ids(InventoryQuery.rows(crossList, search: "", filters: failedOnly)) == ["epd"])
        precondition(InventoryQuery.needsActionCount(crossList) == 1)
        precondition(InventoryQuery.marketplaceOptions(rows, preferred: ["poshmark", "etsy"], includeUnused: false) == ["poshmark", "ebay"])
        precondition(InventoryQuery.marketplaceOptions(rows, preferred: ["poshmark", "etsy"], includeUnused: true) == ["poshmark", "etsy", "ebay"])
        precondition(InventoryQuery.marketplaceCounts(rows, options: ["etsy"], notListed: true)["etsy"] == 5)

        // Sorts: empty values last both ways; SKU compares numerically and ignores case.
        filters = InventoryFilters(status: .draft, sort: .priceAsc)
        precondition(ids(InventoryQuery.rows(rows, search: "", filters: filters)) == ["d", "a", "e"])
        filters.sort = .priceDesc
        precondition(ids(InventoryQuery.rows(rows, search: "", filters: filters)) == ["a", "d", "e"])
        filters.sort = .skuAsc
        precondition(ids(InventoryQuery.rows(rows, search: "", filters: filters)) == ["a", "d", "e"])
        filters.sort = .titleAsc
        precondition(ids(InventoryQuery.rows(rows, search: "", filters: filters)) == ["a", "e", "d"])
        filters.sort = .createdAsc
        precondition(ids(InventoryQuery.rows(rows, search: "", filters: filters)) == ["a", "d", "e"])

        // The desktop's listing-date and sale-date sorts, by the server's oldest
        // live listing date; one never listed or never sold sorts last.
        let dated = try JSONDecoder().decode([ConversationSummary].self, from: Data(#"""
        [
          {"id":"p","title":"P","status":"active","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00","oldest_listed_at":"2026-09-01T00:00:00+00:00"},
          {"id":"q","title":"Q","status":"active","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00","oldest_listed_at":"2026-08-01T00:00:00Z"},
          {"id":"r","title":"R","status":"draft","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00"},
          {"id":"s","title":"S","status":"sold","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00","sold_at":"2026-10-05T00:00:00Z"},
          {"id":"t","title":"T","status":"sold","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00","sold_at":"2026-10-09T00:00:00.5Z"}
        ]
        """#.utf8))
        filters = InventoryFilters(sort: .stalest)
        // Active leaves out the draft r and the sold items s and t.
        precondition(ids(InventoryQuery.rows(dated, search: "", filters: filters)) == ["q", "p"])
        filters.sort = .freshest
        precondition(ids(InventoryQuery.rows(dated, search: "", filters: filters)) == ["p", "q"])
        filters.choose(.soldDesc)
        precondition(filters.status == .sold, "sorting by sale date opens Sold")
        precondition(ids(InventoryQuery.rows(dated, search: "", filters: filters)) == ["t", "s"])
        filters.choose(.priceAsc)
        precondition(filters.status == .sold, "other sorts keep the tab")
        precondition(ListingSort.allCases.map(\.rawValue) == [
            "recent", "created_desc", "created_asc", "modified_desc", "modified_asc", "title_asc", "title_desc",
            "price_desc", "price_asc", "sku_asc", "sku_desc", "stalest", "freshest", "sold_desc",
        ], "same sorts, same order as LISTING_SORTS on the desktop")
        precondition(InventoryQuery.compactCount(999) == "999" && InventoryQuery.compactCount(1121) == "1.1k"
                     && InventoryQuery.compactCount(2000) == "2k" && InventoryQuery.compactCount(150_000) == "150k")

        // Per-marketplace badges: what Anteroom's own records say, in marketplace order.
        let tracked = try JSONDecoder().decode(ConversationSummary.self, from: Data(#"""
        {"id":"f","title":"Levi's","status":"active","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00","direct_marketplaces":["ebay"],"direct_records":{
          "poshmark":{"state":"not_saved","listing_url":null,"failed":true,"fields":2},
          "ebay":{"state":"published","listing_url":"https://www.ebay.com/itm/1","failed":false,"fields":0},
          "depop":{"state":"draft","failed":false,"fields":0},
          "mercari":{"state":"publishing","failed":false,"fields":0},
          "etsy":{"state":"not_saved","failed":false,"fields":0}}}
        """#.utf8))
        let badges = tracked.marketplaceBadges()
        precondition(badges.map(\.marketplace) == ["ebay", "poshmark", "mercari", "depop"], "Not listed stays off the row")
        precondition(badges.map(\.label) == ["Listed", "Needs 2 fields", "Working", "Draft"])
        precondition(badges.map(\.tone) == [.good, .attention, .neutral, .neutral])
        precondition(badges[0].url?.absoluteString == "https://www.ebay.com/itm/1")
        precondition(rows[0].marketplaceBadges().isEmpty, "Rows without records decode and show nothing")
        precondition(MarketplaceBadge(marketplace: "etsy", record: DirectRecord(state: "not_saved", failed: true, fields: 1))?.label == "Needs 1 field")
        precondition(MarketplaceBadge(marketplace: "etsy", record: DirectRecord(state: "not_saved", failed: true, fields: 0))?.tone == .problem)
        precondition(MarketplaceBadge(marketplace: "etsy", record: DirectRecord(state: "pending_review"))?.label == "In review")

        // Required fields not filled yet show before anything is listed, named by the server's count.
        let missing = [MissingField(field: "price", label: "Item price", message: "Depop needs a price."),
                       MissingField(field: "depop_specifics.condition", label: "Condition", message: "Condition is empty.")]
        let ready = tracked.marketplaceBadges(missing: ["etsy": missing, "ebay": missing, "depop": missing, "poshmark": missing])
        precondition(ready.map(\.label) == ["Listed", "Needs 2 fields", "Working", "Needs 2 fields", "Needs 2 fields"],
                     "Live and running keep their state; draft, failed and not listed read the server's count")
        // The web editor's marketplace order, the same on every screen.
        precondition(ready.map(\.marketplace) == ["ebay", "poshmark", "mercari", "depop", "etsy"])
        precondition(rows[0].marketplaceBadges(missing: ["depop": []]).isEmpty, "Nothing missing and no record says nothing")
        precondition(MarketplaceBadge(marketplace: "etsy", record: DirectRecord(state: "not_saved", failed: true, fields: 1),
                                      missing: missing)?.label == "Needs 2 fields", "Rejected fields are already in the count")

        // Imported listings read Listed with their own link; a sale and Anteroom's delist outrank the import.
        let imported = try JSONDecoder().decode(ConversationSummary.self, from: Data(#"""
        {"id":"g","title":"Tee","status":"active","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00","direct_marketplaces":[],"direct_records":{
          "depop":{"state":"draft","failed":false,"fields":0}},
         "vendoo_marketplaces":["ebay","poshmark","mercari","vestiaireApi"],
         "vendoo_listing_urls":{"ebay":"https://www.ebay.com/itm/2"},
         "vendoo_sold_dates":{"mercari":"2026-11-01T12:00:00Z"},
         "removed_marketplaces":["poshmark"]}
        """#.utf8))
        let importedBadges = imported.marketplaceBadges()
        precondition(importedBadges.map(\.marketplace) == ["ebay", "poshmark", "mercari", "depop", "vestiaire"])
        precondition(importedBadges.map(\.label) == ["Listed", "Delisted", "Sold", "Draft", "Listed"])
        precondition(importedBadges[0].url?.absoluteString == "https://www.ebay.com/itm/2")
        precondition(imported.marketplaceBadges(missing: ["poshmark": missing])[1].label == "Delisted", "A delist outranks fields still needed")
        precondition(imported.liveMarketplaces == ["ebay", "mercari", "vestiaire"])
        // The row's logo strip, as on the web: where it is listed or sold, never drafts or fields still needed.
        precondition(imported.rowLogos().map(\.marketplace) == ["ebay", "mercari", "vestiaire"])
        precondition(imported.rowLogos().map(\.sold) == [false, true, false])
        precondition(tracked.rowLogos().map(\.marketplace) == ["ebay"])
        precondition(imported.rowLogos(selling: ["ebay", "poshmark"]).map(\.marketplace) == ["ebay"], "Only the marketplaces the seller sells on")
        precondition(imported.inventoryStatus == "active")
        // Delisted from every marketplace Anteroom can reach: Inactive, under Drafts, whatever else the import names.
        let delisted = try JSONDecoder().decode(ConversationSummary.self, from: Data(#"""
        {"id":"t","title":"Tank","status":"active","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00",
         "vendoo_marketplaces":["ebay","poshmark","sellwild"],"removed_marketplaces":["ebay","poshmark"]}
        """#.utf8))
        precondition(delisted.inventoryStatus == "inactive" && delisted.statusTab == "draft" && delisted.statusLabel == "Inactive")
        // Sellwild stays in Vendoo history but never appears on badges, logos or filters.
        let withSellwild = try JSONDecoder().decode(ConversationSummary.self, from: Data(#"""
        {"id":"sw","title":"Jersey","status":"active","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00",
         "vendoo_marketplaces":["ebay","sellwild","poshmark"]}
        """#.utf8))
        precondition(withSellwild.marketplaceBadges().map(\.marketplace) == ["ebay", "poshmark"])
        precondition(withSellwild.rowLogos().map(\.marketplace) == ["ebay", "poshmark"])
        precondition(withSellwild.filterMarketplaces == ["ebay", "poshmark"])
        precondition(!withSellwild.marketplaceBadges().map(\.marketplace).contains("sellwild"))
        // A live listing stays under Active while a job runs on it (status "listing"), keeping its Listing label.
        let sendingLive = try JSONDecoder().decode(ConversationSummary.self, from: Data(#"""
        {"id":"sl","title":"Jacket","status":"listing","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00",
         "direct_marketplaces":["poshmark"]}
        """#.utf8))
        precondition(sendingLive.inventoryStatus == "listing" && sendingLive.statusTab == "active" && sendingLive.statusLabel == "Listing")
        let sendingDraft = try JSONDecoder().decode(ConversationSummary.self, from: Data(#"""
        {"id":"sd","title":"Scarf","status":"listing","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00"}
        """#.utf8))
        precondition(sendingDraft.inventoryStatus == "listing" && sendingDraft.statusTab == "draft" && sendingDraft.statusLabel == "Listing")
        let sendingDelisted = try JSONDecoder().decode(ConversationSummary.self, from: Data(#"""
        {"id":"sx","title":"Vest","status":"listing","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00",
         "vendoo_marketplaces":["ebay","sellwild"],"removed_marketplaces":["ebay"]}
        """#.utf8))
        precondition(sendingDelisted.inventoryStatus == "listing" && sendingDelisted.statusTab == "draft")
        let sendingAfterSale = try JSONDecoder().decode([ConversationSummary].self, from: Data(#"""
        [
          {"id":"sold-import","title":"Coat","status":"listing","created_at":"","updated_at":"",
           "vendoo_marketplaces":["vestiaireApi"],"vendoo_sold_dates":{"vestiaire":"2026-11-01T12:00:00Z"}},
          {"id":"sold-direct","title":"Hat","status":"listing","created_at":"","updated_at":"",
           "direct_marketplaces":["ebay"],"sold_marketplaces":["ebay"]},
          {"id":"still-live","title":"Shoes","status":"listing","created_at":"","updated_at":"",
           "vendoo_marketplaces":["mercari","ebay","poshmark"],"sold_marketplaces":["mercari"],
           "removed_marketplaces":["ebay"]}
        ]
        """#.utf8))
        precondition(ids(InventoryQuery.rows(sendingAfterSale, search: "", filters: InventoryFilters())) == ["still-live"],
                     "A sold marketplace cannot keep a listing job in Active")
        precondition(InventoryQuery.counts(sendingAfterSale, search: "") == [.draft: 2, .active: 1])
        precondition(sendingAfterSale[0].rowLogos().first?.sold == true)
        precondition(sendingAfterSale[1].liveMarketplaces.isEmpty)
        precondition(sendingAfterSale[1].rowLogos().map(\.marketplace) == ["ebay"])
        precondition(sendingAfterSale[1].rowLogos().map(\.sold) == [true])

        // An item Anteroom recorded as sold is no longer live there, renders as Sold,
        // and still matches Sold-tab marketplace filters where it sold.
        let soldOnPoshmark = try JSONDecoder().decode(ConversationSummary.self, from: Data(#"""
        {"id":"sp","title":"Crop top","status":"sold","created_at":"2026-11-01T00:00:00Z","updated_at":"2026-11-17T00:00:00Z",
         "direct_marketplaces":["poshmark"],"sold_marketplaces":["poshmark"],
         "direct_records":{"poshmark":{"state":"published","listing_url":"https://poshmark.com/listing/1","failed":false,"fields":0}}}
        """#.utf8))
        precondition(soldOnPoshmark.liveMarketplaces.isEmpty, "A sold marketplace is no longer live")
        let soldBadges = soldOnPoshmark.marketplaceBadges()
        precondition(soldBadges.map(\.marketplace) == ["poshmark"])
        precondition(soldBadges.map(\.label) == ["Sold"])
        precondition(soldBadges.map(\.tone) == [.neutral])
        precondition(soldBadges[0].url?.absoluteString == "https://poshmark.com/listing/1")
        precondition(soldOnPoshmark.rowLogos().map(\.marketplace) == ["poshmark"])
        precondition(soldOnPoshmark.rowLogos().map(\.sold) == [true])
        var soldFilter = InventoryFilters(status: .sold)
        soldFilter.marketplaces = ["poshmark"]
        precondition(ids(InventoryQuery.rows([soldOnPoshmark], search: "", filters: soldFilter)) == ["sp"])
        soldFilter.marketplaces = ["mercari"]
        precondition(InventoryQuery.rows([soldOnPoshmark], search: "", filters: soldFilter).isEmpty)
        precondition(InventoryQuery.notListedCount([soldOnPoshmark]) == 0)
        precondition(InventoryQuery.marketplaceCounts([soldOnPoshmark], options: ["poshmark"], notListed: false) == ["poshmark": 1])
        precondition(InventoryQuery.marketplaceOptions([soldOnPoshmark], preferred: ["poshmark"], includeUnused: false) == ["poshmark"])
        // Each marketplace's live price, marked when it is not the item price; unknown stays unknown.
        let priced = try JSONDecoder().decode(ConversationSummary.self, from: Data(#"""
        {"id":"g","title":"Tee","status":"active","created_at":"2026-08-01T00:00:00","updated_at":"2026-10-01T00:00:00","price":25,"direct_records":{
          "ebay":{"state":"published","price":25},
          "poshmark":{"state":"published","price":30},
          "mercari":{"state":"published","price":null},
          "depop":{"state":"draft","price":28}}}
        """#.utf8))
        let pricedBadges = priced.marketplaceBadges()
        precondition(pricedBadges.map(\.marketplace) == ["ebay", "poshmark", "mercari", "depop"])
        precondition(pricedBadges.map(\.price) == [25, 30, nil, nil], "Only a live listing has a price")
        precondition(pricedBadges.map(\.priceDiffers) == [false, true, false, false])
        precondition(MarketplaceBadge(marketplace: "etsy", record: DirectRecord(state: "published", price: 19.99), basePrice: 19.99)?.priceDiffers == false)

        // Suggestions read as a state on the listing's own row.
        let suggestions = try JSONDecoder().decode([Suggestion].self, from: Data(#"""
        [{"conversation_id":"a","kind":"ready_to_generate","title":"Blue shirt","reason":"Photos added"},
         {"conversation_id":"b","kind":"ready_to_review","title":"Red bag","reason":"Generated"},
         {"conversation_id":"c","kind":"stale_active","title":"Old coat","reason":"Listed 75 days ago","age_days":75,"similar_sold":3,"season_fit":"in"}]
        """#.utf8))
        precondition(suggestions.map(\.hint) == ["Ready to generate", "Needs review", "Stale 75 days · 3 like it sold · In season"])
        precondition(Suggestion.hints(suggestions)["b"] == "Needs review")

        // Editing General fields writes only what changed; marketplace data is untouched.
        let document = try JSONDecoder().decode([String: JSONValue].self, from: Data(#"""
        {"title":"Blue shirt","price":12.5,"quantity":2,"labels":["Ready"],"size":38,
         "ebay_specifics":{"Sleeve Length":"Long","Count":[1,2.5,true,null]},"tags":["linen"]}
        """#.utf8))
        let original = GeneralFields(listing: document)
        precondition(original.price == 12.5 && original.quantity == 2 && original.size == "38" && original.labels == ["Ready"])
        var edited = original
        edited.title = "Blue linen shirt"
        edited.price = nil
        let saved = edited.applied(to: document, changedFrom: original)
        precondition(saved["title"] == .string("Blue linen shirt"))
        precondition(saved["price"] == .null)
        precondition(saved["size"] == .int(38), "An unedited number keeps its type")
        precondition(saved["quantity"] == .int(2) && saved["tags"] == document["tags"])
        precondition(saved["ebay_specifics"] == document["ebay_specifics"])
        precondition(saved["description"] == nil, "An unedited absent field stays absent")
        let encoded = try JSONEncoder().encode(saved)
        let reread = try JSONDecoder().decode([String: JSONValue].self, from: encoded)
        precondition(reread == saved)
        // The package weight is pounds plus ounces: 1 lb 2 oz must not read as 2 oz (#2304).
        let packed = GeneralFields(listing: try JSONDecoder().decode([String: JSONValue].self,
                                                                    from: Data(#"{"weight_lb":1,"weight_oz":2}"#.utf8)))
        precondition(packed.weightLb == 1 && packed.weightOz == 2)
        var heavier = packed
        heavier.weightLb = 2
        let repacked = heavier.applied(to: [:], changedFrom: packed)
        precondition(repacked["weight_lb"] == .double(2) && repacked["weight_oz"] == nil)

        // Job events reload the inventory only while a row is generating or working on a marketplace.
        precondition(InventoryQuery.hasWorkInProgress(rows), "Green hat is in progress")
        precondition(!InventoryQuery.hasWorkInProgress(Array(rows.prefix(4))))
        var publishing = rows[0]
        publishing.directRecords = ["ebay": DirectRecord(state: "publishing")]
        precondition(InventoryQuery.hasWorkInProgress([publishing]))
        publishing.directRecords = ["ebay": DirectRecord(state: "published")]
        precondition(!InventoryQuery.hasWorkInProgress([publishing]))

        // Returning to the app reloads only an inventory at least 30 seconds old.
        let loaded = Date(timeIntervalSince1970: 1_800_000_000)
        precondition(InventoryQuery.isStale(loadedAt: nil, now: loaded))
        precondition(!InventoryQuery.isStale(loadedAt: loaded, now: loaded.addingTimeInterval(29)))
        precondition(InventoryQuery.isStale(loadedAt: loaded, now: loaded.addingTimeInterval(30)))
        // A redraw with the same inputs reuses the last rows; a change to any input recomputes.
        var memo = QueryMemo<String, [String]>()
        var computed = 0
        func searched(_ text: String) -> [String] {
            memo.value(for: text) {
                computed += 1
                return ids(InventoryQuery.rows(rows, search: text, filters: InventoryFilters()))
            }
        }
        precondition(searched("") == ["b"] && computed == 1)
        precondition(searched("") == ["b"] && computed == 1, "same inputs: no recompute")
        precondition(searched("coat").isEmpty && computed == 2)
        precondition(searched("") == ["b"] && computed == 3)
        // Sort by, then Order: every sort sits under one field, and switching field keeps the direction.
        precondition(Set(ListingSort.Field.allCases.flatMap { $0.orders.map(\.sort) }) == Set(ListingSort.allCases))
        precondition(ListingSort.createdAsc.field == .created && ListingSort.stalest.field == .listed)
        precondition(ListingSort.createdAsc.switching(to: .price) == .priceAsc)
        precondition(ListingSort.priceDesc.switching(to: .sold) == .soldDesc)
        precondition(ListingSort.recent.switching(to: .title) == .titleAsc)
        // ISO-8601 date parsing: standard, fractional seconds, offsets, and bare UTC strings.
        let wholeDate = ServerDate.parse("2026-11-01T10:00:00Z")
        let bareDate = ServerDate.parse("2026-11-01T10:00:00")
        let offsetDate = ServerDate.parse("2026-11-01T05:00:00-05:00")
        let fractionalDate = ServerDate.parse("2026-11-01T10:00:00.250000Z")
        let bareFractionalDate = ServerDate.parse("2026-11-01T10:00:00.250000")
        let offsetFractionalDate = ServerDate.parse("2026-11-01T05:00:00.250-05:00")
        precondition(wholeDate != nil && wholeDate == bareDate && wholeDate == offsetDate)
        precondition(fractionalDate != nil && fractionalDate == bareFractionalDate && fractionalDate == offsetFractionalDate)
        precondition(abs(fractionalDate!.timeIntervalSince(wholeDate!) - 0.25) < 0.0001)
        precondition(ServerDate.parse(nil) == nil && ServerDate.parse("") == nil && ServerDate.parse("not-a-date") == nil)

        // Labels include and exclude together; Inactive and price drift narrow like the web.
        let guarded = try JSONDecoder().decode([ConversationSummary].self, from: Data(#"""
        [
          {"id":"s","title":"Summer dress","status":"active","created_at":"2026-10-01T10:00:00","updated_at":"2026-10-01T10:00:00","vendoo_labels":["Summer"],"direct_marketplaces":["ebay"]},
          {"id":"k","title":"Summer top","status":"active","created_at":"2026-10-01T10:00:00","updated_at":"2026-10-01T10:00:00","vendoo_labels":["Summer","Consigned"],"direct_marketplaces":["ebay"]},
          {"id":"w","title":"Coat","status":"active","created_at":"2026-10-01T10:00:00","updated_at":"2026-10-01T10:00:00","vendoo_labels":["Winter"],"direct_marketplaces":["etsy"],
           "direct_records":{"etsy":{"state":"published","inactive":true}},"inactive_marketplaces":["etsy"],
           "price_drift":[{"marketplace":"mercari","expected":55,"price":70,"source":"override"}]}
        ]
        """#.utf8))
        var labelled = InventoryFilters()
        labelled.cycleLabel("Summer")
        labelled.cycleLabel("Consigned")
        labelled.cycleLabel("consigned")
        precondition(labelled.labelState("Consigned") == .exclude && labelled.activeCount == 2)
        precondition(ids(guarded.filter { InventoryQuery.matchesFilters($0, labelled) }) == ["s"])
        labelled.cycleLabel("Consigned")
        precondition(labelled.excludeLabels.isEmpty)
        var flagged = InventoryFilters()
        flagged.inactive = true
        precondition(ids(guarded.filter { InventoryQuery.matchesFilters($0, flagged) }) == ["w"])
        flagged = InventoryFilters()
        flagged.priceDrift = true
        precondition(ids(guarded.filter { InventoryQuery.matchesFilters($0, flagged) }) == ["w"])
        precondition(InventoryQuery.labelOptions(guarded) == ["Consigned", "Summer", "Winter"])
        let inactiveBadge = guarded[2].marketplaceBadges().first { $0.marketplace == "etsy" }
        precondition(inactiveBadge?.label == "Inactive" && inactiveBadge?.tone == .neutral)
        precondition(guarded[2].rowLogos().map(\.marketplace) == ["etsy"])
        precondition(guarded[2].rowLogos().map(\.sold) == [false])

        print("Inventory tests passed")
    }

    private static func ids(_ rows: [ConversationSummary]) -> [String] { rows.map(\.id) }
}

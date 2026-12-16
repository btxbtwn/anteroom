import Foundation

/// List, Update and Delist rows follow the web's rules (MarketplacesSection.tsx), and
/// each confirmation names every marketplace it acts on.
@main
struct MarketplaceActionsTests {
    static func main() throws {
        let drafts = try JSONDecoder().decode([String: NativeDraftState].self, from: Data(#"""
        {
          "ebay": {"state":"published","revision_id":"r1","listing_url":"https://www.ebay.com/itm/1","running":false},
          "poshmark": {"state":"publishing","action":"list","running":true,"progress":{"label":"Uploading photos"}},
          "mercari": {"state":"unknown","error":"Chrome stopped answering."},
          "depop": {"state":"draft","error":"Add a size.","error_code":"missing_fields"}
        }
        """#.utf8))
        let live = try JSONDecoder().decode([String: MarketplaceLiveListing].self, from: Data(#"""
        {"ebay": {"url":"https://www.ebay.com/itm/1","listing_id":"1","source":"anteroom","sold_here":false,"state":"live"}}
        """#.utf8))
        let all = Set(MarketplaceActions.order)

        let rows = Dictionary(uniqueKeysWithValues: MarketplaceActions.rows(
            actionable: all, drafts: drafts, live: live, revisionID: "r2").map { ($0.marketplace, $0) })

        // Live on eBay: Delist, not List, and the newer saved version is noted.
        let ebay = rows["ebay"]!
        precondition(ebay.label == "Listed" && ebay.tone == .live && ebay.canDelist && !ebay.canList)
        precondition(ebay.detail == "Your latest edits aren't on eBay yet.")
        precondition(ebay.link?.absoluteString == "https://www.ebay.com/itm/1")
        // A live listing behind the saved version offers Update.
        precondition(ebay.canUpdate && ebay.outdated)
        let current = MarketplaceActions.rows(actionable: ["ebay"], drafts: drafts, live: live, revisionID: "r1")[0]
        precondition(current.canUpdate && !current.outdated)

        // A running List shows its step and allows nothing else.
        let poshmark = rows["poshmark"]!
        precondition(poshmark.label == "Listing…" && poshmark.running && !poshmark.canList && !poshmark.canDelist)
        precondition(poshmark.detail == "Uploading photos…")
        // One an AI assistant started says which.
        let byAgent = try JSONDecoder().decode(NativeDraftState.self, from: Data(#"""
        {"state":"publishing","action":"list","running":true,"progress":{"label":"Listing"},"requested_by":"mcp:Claude"}
        """#.utf8))
        precondition(MarketplaceActions.status("poshmark", live: nil, draft: byAgent, revisionID: "r2").detail
            == "Listing… · From Claude (AI assistant)")

        // An outcome nobody confirmed must be checked before acting again.
        let mercari = rows["mercari"]!
        precondition(mercari.label == "Unconfirmed" && mercari.unconfirmed && !mercari.canList)
        precondition(mercari.link == nil)
        let original = try JSONDecoder().decode(MarketplaceLiveListing.self, from: Data(#"""
        {"url":"https://www.mercari.com/us/item/m1","listing_id":"m1","sold_here":false,"state":"failed"}
        """#.utf8))
        let unconfirmedDelist = MarketplaceActions.status("mercari", live: original, draft: drafts["mercari"], revisionID: "r2")
        precondition(unconfirmedDelist.label == "Unconfirmed")
        precondition(unconfirmedDelist.link?.absoluteString == original.url && unconfirmedDelist.linkLabel == "View")

        // A refused List can be tried again; never listed anywhere can be listed.
        precondition(rows["depop"]!.label == "Not listed" && rows["depop"]!.tone == .failed && rows["depop"]!.canList)
        // A refusal about the listing offers Ask chat; one chat cannot fix (a sign-in, an outage) does not.
        precondition(rows["depop"]!.chatPrompt?.contains("Depop failed. Anteroom said: Add a size.") == true)
        precondition(rows["depop"]!.chatPrompt?.contains("plain words") == true)
        let outage = try JSONDecoder().decode(NativeDraftState.self, from: Data(#"""
        {"state":"not_saved","error":"Etsy is having trouble right now.","error_code":"network"}
        """#.utf8))
        precondition(MarketplaceActions.status("etsy", live: nil, draft: outage, revisionID: nil).chatPrompt == nil)
        // Depop's ship-from address lives in the seller's Depop account, which chat cannot change (as the web's chatCanFix).
        let address = try JSONDecoder().decode(NativeDraftState.self, from: Data(#"""
        {"state":"draft","error":"Depop has no ship-from address Anteroom can use. Add or choose one in Depop.","error_code":"rejected"}
        """#.utf8))
        precondition(MarketplaceActions.status("depop", live: nil, draft: address, revisionID: nil).chatPrompt == nil)
        precondition(rows["etsy"]!.label == "Not listed" && rows["etsy"]!.canList && !rows["etsy"]!.canDelist)
        precondition(!rows["etsy"]!.canUpdate)
        precondition(!poshmark.canUpdate && !mercari.canUpdate)

        // Only the marketplaces the server can act on get a row, in the web's order.
        let some = MarketplaceActions.rows(actionable: ["depop", "ebay"], drafts: drafts, live: live, revisionID: "r2")
        precondition(some.map(\.marketplace) == ["ebay", "depop"])

        // A sold item is not listed anywhere else, and the sold listing is not delisted.
        let sold = try JSONDecoder().decode([String: MarketplaceLiveListing].self, from: Data(#"""
        {"mercari": {"url":"https://www.mercari.com/us/item/m1","listing_id":"m1","sold_here":true,"state":"live"}}
        """#.utf8))
        let soldRows = MarketplaceActions.rows(actionable: all, drafts: [:], live: sold, revisionID: "r2")
        precondition(soldRows.allSatisfy { !$0.canList })
        precondition(soldRows.first { $0.marketplace == "mercari" }!.label == "Sold here")
        precondition(!soldRows.first { $0.marketplace == "mercari" }!.canDelist)

        // Delisting in progress, and a delisted listing that can be listed again.
        let gone = try JSONDecoder().decode([String: MarketplaceLiveListing].self, from: Data(#"""
        {"etsy": {"url":null,"listing_id":"e1","sold_here":false,"state":"deleting"},
         "depop": {"url":null,"listing_id":null,"sold_here":false,"state":"deleted"}}
        """#.utf8))
        let goneRows = Dictionary(uniqueKeysWithValues: MarketplaceActions.rows(
            actionable: all, drafts: [:], live: gone, revisionID: "r2").map { ($0.marketplace, $0) })
        precondition(goneRows["etsy"]!.label == "Delisting…" && goneRows["etsy"]!.running && !goneRows["etsy"]!.canDelist)
        precondition(goneRows["depop"]!.label == "Delisted" && goneRows["depop"]!.canList)
        // A delisted listing keeps its ID and may still have a published record; it can be listed again.
        let delisted = try JSONDecoder().decode([String: MarketplaceLiveListing].self, from: Data(#"""
        {"mercari": {"url":"https://www.mercari.com/us/item/m1","listing_id":"m1","sold_here":false,"state":"deleted"}}
        """#.utf8))
        precondition(MarketplaceActions.status("mercari", live: delisted["mercari"], draft: drafts["mercari"], revisionID: "r2").link == nil)
        let stale = try JSONDecoder().decode([String: NativeDraftState].self, from: Data(#"""
        {"mercari": {"state":"published","revision_id":"r2","listing_url":"https://www.mercari.com/us/item/m1"}}
        """#.utf8))
        let relist = MarketplaceActions.rows(actionable: ["mercari"], drafts: stale, live: delisted, revisionID: "r2")[0]
        precondition(relist.label == "Delisted" && relist.canList && !relist.canUpdate && !relist.canDelist)

        // Confirmations name each marketplace and say what Delist does there.
        let one = MarketplaceActions.listQuestion(title: "Blue shirt", marketplace: "ebay")
        precondition(one.title == "List “Blue shirt” on eBay?" && one.button == "List on eBay")
        precondition(!one.message.contains("Chrome"))
        let chrome = MarketplaceActions.listQuestion(title: "Blue shirt", marketplace: "depop")
        precondition(chrome.message.contains("Keep Anteroom open in desktop Chrome for Depop."))
        let update = MarketplaceActions.updateQuestion(title: "Blue shirt", marketplace: "poshmark")
        precondition(update.title == "Update the live Poshmark listing for “Blue shirt” with what's saved in Anteroom?")
        precondition(update.button == "Update on Poshmark" && update.message.contains("already up") && update.message.contains("Chrome"))
        precondition(update.message.contains("Poshmark uses Cloud when connected."))
        let delist = MarketplaceActions.delistQuestion(title: "Blue shirt", marketplaces: ["ebay", "mercari"])
        precondition(delist.title == "Delist “Blue shirt” from 2 marketplaces?" && delist.button == "Delist from 2")
        precondition(delist.message.contains("• eBay: ended\n• Mercari: deleted"))
        precondition(delist.message.contains("Keep Anteroom open in desktop Chrome for Mercari."))

        // Mercari HTTP(S) links open in-app Safari so Universal Links do not drop to Mercari's home screen.
        precondition(MarketplaceActions.opensInAppBrowser(URL(string: "https://www.mercari.com/us/item/m1")!, marketplace: "mercari"))
        precondition(MarketplaceActions.opensInAppBrowser(URL(string: "https://mercari.com/us/item/m1/")!, marketplace: "ebay"))
        precondition(!MarketplaceActions.opensInAppBrowser(URL(string: "mercari://item/m1")!, marketplace: "mercari"))
        precondition(!MarketplaceActions.opensInAppBrowser(URL(string: "https://www.ebay.com/itm/1")!, marketplace: "ebay"))
        precondition(!MarketplaceActions.opensInAppBrowser(URL(string: "https://poshmark.com/listing/1")!, marketplace: "poshmark"))
        precondition(!MarketplaceActions.opensInAppBrowser(URL(string: "https://www.depop.com/products/1")!, marketplace: "depop"))
        precondition(!MarketplaceActions.opensInAppBrowser(URL(string: "https://www.etsy.com/listing/1")!, marketplace: "etsy"))
        let everywhere = MarketplaceActions.listEverywhereQuestion(title: "Blue shirt", marketplaces: ["ebay", "etsy", "depop"])
        precondition(everywhere.title == "List “Blue shirt” on 3 marketplaces?" && everywhere.button == "List on 3 marketplaces")
        precondition(everywhere.message.contains("eBay, Etsy and Depop") && everywhere.message.contains("desktop Chrome for Depop"))
        precondition(MarketplaceActions.listEverywhereQuestion(title: "Blue shirt", marketplaces: ["ebay"]) == one)

        // A stale saved form gap calls for Reload fields; a reload refusal says what failed and to try again.
        let staleGap = NativePreflight.Gap(field: "direct_category_ids.mercari",
                                           message: "The form's category or dependent choices changed. Reload its fields before listing.",
                                           blocking: true)
        let otherGap = NativePreflight.Gap(field: "price", message: "Add a price.", blocking: true)
        precondition(MarketplaceActions.needsFieldReload(gaps: [staleGap]))
        precondition(!MarketplaceActions.needsFieldReload(gaps: [otherGap]))
        precondition(MarketplaceActions.needsFieldReload(gaps: [], detail: "Mercari: Reload its fields before listing."))
        precondition(!MarketplaceActions.needsFieldReload(gaps: [], detail: nil))
        precondition(MarketplaceActions.reloadFailureMessage(marketplace: "mercari", detail: "The listing changed.")
            == "Mercari fields could not be reloaded: The listing changed. Press Reload fields to try again.")
        precondition(MarketplaceActions.reloadFailureMessage(marketplace: "ebay", detail: "  ")
            == "eBay fields could not be reloaded. Press Reload fields to try again.")
        // The shared contract's form refresh input and result encode and decode their revision.
        let refreshInput = try JSONEncoder().encode(FormRefreshInput(revisionID: "r1"))
        precondition(String(data: refreshInput, encoding: .utf8) == #"{"revision_id":"r1"}"#)
        let refreshResult = try JSONDecoder().decode(FormRefreshResult.self, from: Data(#"{"revision_id":"r2"}"#.utf8))
        precondition(refreshResult.revisionID == "r2")

        // A rate limit counts down from the marketplace's retry time.
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        precondition(MarketplaceActions.secondsUntil("2027-01-15T08:00:30Z", now: now) == 30)
        precondition(MarketplaceActions.secondsUntil(nil, now: now) == 0)
        print("MarketplaceActionsTests passed")
    }
}

import XCTest
@testable import Anteroom

@MainActor
final class MarketplacePriceTests: XCTestCase {
    private func priceField(path: String = "price", key: String = "price") throws -> NativeField {
        let json = """
        {"key":"\(key)","path":"\(path)","label":"Item price","input_type":"number"}
        """
        return try JSONDecoder().decode(NativeField.self, from: Data(json.utf8))
    }

    func testLockedMarketplacePriceShowsOverGeneralAndUnlockedFollowsGeneral() async throws {
        let id = "price-\(UUID().uuidString)"
        StubProtocol.answer([{ request in
            if request.url?.path.hasSuffix("/screen") == true {
                return .init(status: 200, body: """
                {"conversation":{"id":"\(id)","title":"Jacket","status":"draft","created_at":"","updated_at":"","notes":"{}"},
                 "listing":{"conversation_id":"\(id)","listing":{
                     "title":"Jacket",
                     "price":12,
                     "seller_fields":["depop_specifics.price"],
                     "depop_specifics":{"price":10.8},
                     "poshmark_specifics":{"poshmarkPrice":9}
                 },"current_revision_id":"rev-1","revision_count":1,"can_send":false},
                 "photos":[],"messages":[],"jobs":[],"activity":{}}
                """)
            }
            return .init(status: 500, body: #"{"detail":"Not needed for this test"}"#)
        }])

        let model = ListingEditorModel(api: StubSignIn().api(), listing: .init(id: id, title: "Jacket"))
        await model.load()

        let field = try priceField()
        XCTAssertEqual(model.value(field, marketplace: "depop"), .double(10.8),
                       "Depop price locked in seller_fields shows Depop's own price")
        XCTAssertEqual(model.value(field, marketplace: "poshmark"), .int(12),
                       "Poshmark price not locked in seller_fields follows General price")
        XCTAssertEqual(model.value(field), .int(12),
                       "Without a marketplace context, price reads General")
    }

    func testEditingMarketplacePriceWritesToMarketplaceKeyNotGeneral() async throws {
        let id = "price-edit-\(UUID().uuidString)"
        StubProtocol.answer([{ request in
            if request.url?.path.hasSuffix("/screen") == true {
                return .init(status: 200, body: """
                {"conversation":{"id":"\(id)","title":"Jacket","status":"draft","created_at":"","updated_at":"","notes":"{}"},
                 "listing":{"conversation_id":"\(id)","listing":{
                     "title":"Jacket",
                     "price":12,
                     "seller_fields":[],
                     "depop_specifics":{},
                     "poshmark_specifics":{}
                 },"current_revision_id":"rev-1","revision_count":1,"can_send":false},
                 "photos":[],"messages":[],"jobs":[],"activity":{}}
                """)
            }
            if request.httpMethod == "PUT", request.url?.path.hasSuffix("/listing") == true {
                return .init(status: 200, body: """
                {"ok":true,
                 "listing":{"title":"Jacket","price":12,"seller_fields":["depop_specifics.price","poshmark_specifics.poshmarkPrice"],
                            "depop_specifics":{"price":10.8},"poshmark_specifics":{"poshmarkPrice":11}},
                 "revision_id":"rev-2",
                 "etsy_eligible":false,
                 "validation":{"valid":true,"errors":[],"warnings":[],"info":[],"can_send":true}}
                """)
            }
            return .init(status: 500, body: #"{"detail":"Not needed for this test"}"#)
        }])

        let model = ListingEditorModel(api: StubSignIn().api(), listing: .init(id: id, title: "Jacket"))
        await model.load()

        let field = try priceField()
        model.setValue(.double(10.8), for: field, marketplace: "depop")
        model.setValue(.int(11), for: field, marketplace: "poshmark")

        XCTAssertNil(model.pending["price"], "Editing a marketplace price must not write General price")
        XCTAssertEqual(model.pending["depop_specifics.price"], .double(10.8))
        XCTAssertEqual(model.pending["poshmark_specifics.poshmarkPrice"], .int(11))
        XCTAssertEqual(model.value(field, marketplace: "depop"), .double(10.8))
        XCTAssertEqual(model.value(field, marketplace: "poshmark"), .int(11))

        let ok = await model.save()
        XCTAssertTrue(ok)
        let put = try XCTUnwrap(StubProtocol.requests.first { $0.httpMethod == "PUT" && $0.url?.path.hasSuffix("/listing") == true })
        let body = try XCTUnwrap(put.httpBody)
        let savedBody = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        let listing = try XCTUnwrap(savedBody["listing"] as? [String: Any])
        XCTAssertEqual(listing["price"] as? Double, 12)
        let depop = try XCTUnwrap(listing["depop_specifics"] as? [String: Any])
        XCTAssertEqual(depop["price"] as? Double, 10.8)
        let poshmark = try XCTUnwrap(listing["poshmark_specifics"] as? [String: Any])
        XCTAssertEqual(poshmark["poshmarkPrice"] as? Double, 11)
        XCTAssertEqual(model.value(field, marketplace: "depop"), .double(10.8))
        XCTAssertEqual(model.value(field, marketplace: "poshmark"), .int(11))
    }

    func testStoragePathMapsAllMarketplaces() throws {
        let field = try priceField()
        XCTAssertEqual(ListingEditorModel.storagePath(for: field, marketplace: "ebay"), "ebay_specifics.price")
        XCTAssertEqual(ListingEditorModel.storagePath(for: field, marketplace: "poshmark"), "poshmark_specifics.poshmarkPrice")
        XCTAssertEqual(ListingEditorModel.storagePath(for: field, marketplace: "mercari"), "mercari_specifics.price")
        XCTAssertEqual(ListingEditorModel.storagePath(for: field, marketplace: "depop"), "depop_specifics.price")
        XCTAssertEqual(ListingEditorModel.storagePath(for: field, marketplace: "etsy"), "etsy_specifics.price")
        XCTAssertEqual(ListingEditorModel.storagePath(for: field, marketplace: nil), "price")
    }
}

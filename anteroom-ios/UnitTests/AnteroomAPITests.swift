import XCTest
@testable import Anteroom

final class AnteroomAPITests: XCTestCase {
    private var signIn: StubSignIn!
    private var api: AnteroomAPI!

    override func setUp() {
        super.setUp()
        signIn = StubSignIn()
        api = signIn.api()
    }

    // MARK: Request building

    func testSizeTagReadUsesOrderedPhotosAndDecodesZero() async throws {
        StubProtocol.answer(.init(status: 200, body: #"{"photos_read":2,"status":"accepted","size":"0","sizes":["0"]}"#))
        let result: SizeTagReadResult = try await api.readSizeTags(jpegs: [Data("FIRST".utf8), Data("SECOND".utf8)])
        XCTAssertEqual(result.size, "0")
        let sent = try XCTUnwrap(StubProtocol.requests.first)
        XCTAssertEqual(sent.url?.path, "/api/size-tags/read")
        XCTAssertEqual(sent.timeoutInterval, 180)
        XCTAssertEqual(sent.httpMethod, "POST")
        XCTAssertTrue(sent.value(forHTTPHeaderField: "Content-Type")?.hasPrefix("multipart/form-data; boundary=") == true)
        let body = String(decoding: try XCTUnwrap(sent.httpBody), as: UTF8.self)
        XCTAssertTrue(body.contains("name=\"files\"; filename=\"photo0.jpg\""))
        XCTAssertTrue(body.contains("name=\"files\"; filename=\"photo1.jpg\""))
        XCTAssertLessThan(try XCTUnwrap(body.range(of: "FIRST")?.lowerBound), try XCTUnwrap(body.range(of: "SECOND")?.lowerBound))
        XCTAssertFalse(body.contains("name=\"garment\""))
    }

    func testSizeTagReadNamesAnOlderServer() async throws {
        StubProtocol.answer(.init(status: 404, body: #"{"detail":"Not Found"}"#))
        do { _ = try await api.readSizeTags(jpegs: []); XCTFail("Expected update guidance") }
        catch { XCTAssertTrue(error.localizedDescription.contains("Update Anteroom on the server")) }
        XCTAssertEqual(StubProtocol.requests.count, 1)
    }

    func testSizeTagProviderDetailIsShownWithoutRetry() async throws {
        StubProtocol.answer(.init(status: 502, body: #"{"detail":"Photo provider could not read the size in these photos."}"#))
        do { _ = try await api.readSizeTags(jpegs: []); XCTFail("Expected provider error") }
        catch { XCTAssertEqual(error.localizedDescription, "Photo provider could not read the size in these photos.") }
        XCTAssertEqual(StubProtocol.requests.count, 1)
    }

    func testNoteSaveUsesChangedKeysOnly() async throws {
        StubProtocol.answer(.init(status: 200, body: #"{"ok":true}"#))
        try await api.saveNotes("a", changes: ["sku": .string("A")])
        let json = try XCTUnwrap(StubProtocol.requests.first?.json)
        XCTAssertNil(json["notes"])
        XCTAssertEqual((json["note_changes"] as? [String: String]), ["sku": "A"])
    }

    func testReadCarriesTokenAndPath() async throws {
        StubProtocol.answer(.init(status: 200, body: #"[{"id":"a","title":"Blue shirt","status":"draft","created_at":"2026-11-01T10:00:00","updated_at":"2026-11-01T10:00:00"}]"#))
        let rows = try await api.listings()
        XCTAssertEqual(rows.map(\.id), ["a"])
        let sent = try XCTUnwrap(StubProtocol.requests.first)
        XCTAssertEqual(sent.httpMethod, "GET")
        XCTAssertEqual(sent.url?.absoluteString, "https://anteroom.test/api/conversations")
        XCTAssertEqual(sent.value(forHTTPHeaderField: "Authorization"), "Bearer token-1")
        XCTAssertEqual(sent.value(forHTTPHeaderField: "Accept"), "application/json")
    }

    func testSaveSendsJSONBodyWithExpectedRevision() async throws {
        StubProtocol.answer(.init(status: 200, body: #"{"ok":true,"listing":{"title":"New"},"revision_id":"r2","etsy_eligible":true,"validation":{"valid":true,"errors":[],"warnings":[],"info":[],"can_send":true}}"#))
        let result = try await api.saveListing("a", ListingSave(listing: ["title": .string("New")], expectedRevisionID: "r1"))
        XCTAssertEqual(result.revisionID, "r2")
        let sent = try XCTUnwrap(StubProtocol.requests.first)
        XCTAssertEqual(sent.httpMethod, "PUT")
        XCTAssertEqual(sent.url?.path, "/api/conversations/a/listing")
        XCTAssertEqual(sent.value(forHTTPHeaderField: "Content-Type"), "application/json")
        XCTAssertEqual(sent.json?["expected_revision_id"] as? String, "r1")
        XCTAssertEqual((sent.json?["listing"] as? [String: Any])?["title"] as? String, "New")
    }

    func testMarkdownSendsTheReviewedRevisionAndReportsAStalePrice() async throws {
        StubProtocol.answer(.init(status: 200, body: #"{"applied":[],"skipped":[{"conversation_id":"a","reason":"This listing changed since you reviewed it"}]}"#))
        let result = try await api.applyMarkdowns([
            MarkdownDrop(conversationID: "a", price: 32, expectedRevisionID: "reviewed")
        ])
        let sent = try XCTUnwrap(StubProtocol.requests.first)
        XCTAssertEqual(sent.httpMethod, "POST")
        XCTAssertEqual(sent.url?.path, "/api/price-drop/batch")
        let drops = try XCTUnwrap(sent.json?["drops"] as? [[String: Any]])
        XCTAssertEqual(drops.first?["expected_revision_id"] as? String, "reviewed")
        XCTAssertEqual(drops.first?["price"] as? Double, 32)
        XCTAssertTrue(result.applied.isEmpty)
        XCTAssertEqual(result.skipped.first?.reason, "This listing changed since you reviewed it")
    }

    func testCreateListingSendsNoTitleAndOptionalNotes() async throws {
        StubProtocol.answer(.init(status: 200, body: #"{"id":"n","title":"New Listing","status":"draft","created_at":"2026-11-01T10:00:00","updated_at":"2026-11-01T10:00:00","notes":""}"#))
        _ = try await api.createListing()
        let plain = try XCTUnwrap(StubProtocol.requests.last)
        XCTAssertEqual(plain.httpMethod, "POST")
        XCTAssertEqual(plain.url?.path, "/api/conversations")
        XCTAssertEqual(plain.json?.count, 0)

        StubProtocol.answer(.init(status: 200, body: #"{"id":"m","title":"New Listing","status":"draft","created_at":"2026-11-01T10:00:00","updated_at":"2026-11-01T10:00:00","notes":""}"#))
        _ = try await api.createListing(notes: #"{"sku":"BX-1"}"#)
        let withNotes = try XCTUnwrap(StubProtocol.requests.last)
        XCTAssertEqual(withNotes.json?["notes"] as? String, #"{"sku":"BX-1"}"#)
        XCTAssertNil(withNotes.json?["title"])
    }

    func testStockLocationsDecodeAndAnItemIsPlacedOrCleared() async throws {
        StubProtocol.answer(.init(status: 200, body: #"{"locations":[{"id":"a","name":"City A","postal_code":"71101","items":2}]}"#))
        let locations = try await api.stockLocations()
        XCTAssertEqual(locations.map(\.label), ["City A · 71101"])
        XCTAssertEqual(StubProtocol.requests.last?.url?.path, "/api/stock-locations")

        let saved = #"{"id":"n","title":"Tee","status":"draft","created_at":"2026-11-01T10:00:00","updated_at":"2026-11-01T10:00:00","notes":""}"#
        StubProtocol.answer(.init(status: 200, body: saved))
        try await api.setStockLocation("n", locationID: "a")
        let placed = try XCTUnwrap(StubProtocol.requests.last)
        XCTAssertEqual(placed.httpMethod, "PATCH")
        XCTAssertEqual(placed.url?.path, "/api/conversations/n")
        XCTAssertEqual(placed.json?["stock_location_id"] as? String, "a")

        StubProtocol.answer(.init(status: 200, body: saved))
        try await api.setStockLocation("n", locationID: nil)
        // Null clears the location; an absent key would leave it as it was.
        XCTAssertTrue(StubProtocol.requests.last?.json?["stock_location_id"] is NSNull)
    }

    func testReadMeasurementsSendsPhotosGarmentAndSizeAsAForm() async throws {
        StubProtocol.answer(.init(status: 200, body: #"{"photos_read":1,"measurements":{"waist":{"status":"accepted","value":16,"reads":[16,16]}}}"#))
        let reading = try await api.readMeasurements(
            jpegs: [Data("one".utf8), Data("two".utf8)], garment: .pants, size: " 8 ", title: "Women's jeans"
        )
        XCTAssertEqual(reading.photosRead, 1)
        XCTAssertEqual(reading.measurements["waist"]?.value, 16)
        let sent = try XCTUnwrap(StubProtocol.requests.last)
        XCTAssertEqual(sent.url?.path, "/api/measurements/read")
        XCTAssertTrue(sent.value(forHTTPHeaderField: "Content-Type")?.hasPrefix("multipart/form-data; boundary=") == true)
        let body = String(decoding: try XCTUnwrap(sent.httpBody), as: UTF8.self)
        XCTAssertEqual(body.components(separatedBy: "name=\"files\"").count - 1, 2)
        XCTAssertTrue(body.contains("name=\"garment\"\r\n\r\npants\r\n"))
        XCTAssertTrue(body.contains("name=\"size\"\r\n\r\n8\r\n"))
        XCTAssertTrue(body.contains("name=\"title\"\r\n\r\nWomen's jeans\r\n"))
    }

    func testQueryItemsAreEncoded() async throws {
        StubProtocol.answer(.init(status: 200, body: #"{"rows":[]}"#))
        _ = try await api.searchEbayCategories("linen t-shirt")
        let url = try XCTUnwrap(StubProtocol.requests.first?.url)
        let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems
        XCTAssertEqual(query, [URLQueryItem(name: "q", value: "linen t-shirt")])
    }

    func testSubscriptionLoadsPlanUsageAndTerms() async throws {
        StubProtocol.answer(.init(status: 200, body: """
        {"plan":{"id":"free","name":"Free","tagline":"Try Anteroom","monthly_price_cents":0,"annual_price_cents":0,
          "monthly_credits":25,"credits_one_time":true,"monthly_listed_items":10,
          "features":{"core_sync":false,"growth_automations":false,"plaid_expenses":false,"mcp_access":false},
          "billing_interval":"monthly","unlimited":false},
         "period":"2026-11","resets_at":"2026-12-01T00:00:00Z","limits_enforced":false,
         "credits":{"used":0,"limit":25,"remaining":25,"one_time":true,
           "breakdown":{"ai_listing":{"count":0,"credits":0},"ai_listing_refund":{"count":0,"credits":0},
             "photo_cutout":{"count":0,"credits":0},"photo_studio":{"count":0,"credits":0},
             "photo_refund":{"count":0,"credits":0},"measurement_read":{"count":0,"credits":0},
             "measurement_refund":{"count":0,"credits":0},"comps_refresh":{"count":0,"credits":0},
             "comps_refund":{"count":0,"credits":0}}},
         "listed_items":{"used":0,"limit":10,"remaining":10},
         "credit_weights":{"ai_listing":5,"photo_cutout":1,"photo_studio":5,"measurement_read":4,"comps_refresh":2,"manual_listing":0},
         "plans":[],
         "billing_terms":{"billing_enabled":false,"price_summary":"Free — $0","trial_days":0,
           "trial_summary":"The Free plan is free for as long as you use it.","next_renewal_at":null,
           "renewal_summary":"The Free plan has no charge and doesn’t renew.",
           "refund_summary":"No plan charges are being taken, so there is nothing to refund.",
           "cancellation_summary":"You’re on the Free plan. There’s nothing to cancel.",
           "cancellation_self_serve":false,"cancellation_support_email":"support@myanteroom.com"}}
        """))
        let summary = try await api.subscription()
        XCTAssertEqual(summary.plan.name, "Free")
        XCTAssertEqual(summary.credits.used, 0)
        XCTAssertEqual(summary.billingTerms?.trialDays, 0)
        XCTAssertEqual(summary.billingTerms?.priceSummary, "Free — $0")
        let sent = try XCTUnwrap(StubProtocol.requests.first)
        XCTAssertEqual(sent.httpMethod, "GET")
        XCTAssertEqual(sent.url?.path, "/api/settings/subscription")
    }

    // MARK: Error mapping

    func testServerSentenceBecomesTheMessage() async {
        StubProtocol.answer(.init(status: 409, body: #"{"detail":"Changed on another device."}"#))
        do {
            _ = try await api.listing("a")
            XCTFail("Expected an error")
        } catch let error as APIError {
            XCTAssertEqual(error.status, 409)
            XCTAssertTrue(error.isConflict)
            XCTAssertEqual(error.localizedDescription, "Changed on another device.")
        } catch {
            XCTFail("Unexpected \(error)")
        }
    }

    func testValidationIssuesAreJoined() async {
        let api = self.api!
        StubProtocol.answer(.init(status: 422, body: #"{"detail":[{"loc":["body","listing","price"],"msg":"Price is required","type":"missing"},{"loc":["body","listing","title"],"msg":"Title is too long","type":"string_too_long"}]}"#))
        await Self.assertMessage("Price is required\nTitle is too long") { _ = try await api.listing("a") }
    }

    func testUnreadableErrorSaysTryAgain() async {
        let api = self.api!
        StubProtocol.answer(.init(status: 502, body: "<html>bad gateway</html>"))
        await Self.assertMessage("Something went wrong (502). Try again.") { _ = try await api.listing("a") }
    }

    // MARK: Seller confirmation

    func testRefreshMarketplaceFormSendsRevisionAndDecodesSavedRevision() async throws {
        StubProtocol.answer(.init(status: 200, body: #"{"revision_id":"r2"}"#))
        let result = try await api.refreshMarketplaceForm("a", marketplace: "mercari", revisionID: "r1")
        XCTAssertEqual(result.revisionID, "r2")
        let sent = try XCTUnwrap(StubProtocol.requests.first)
        XCTAssertEqual(sent.httpMethod, "POST")
        XCTAssertEqual(sent.url?.path, "/api/conversations/a/native-marketplaces/mercari/form/refresh")
        XCTAssertEqual(sent.json?["revision_id"] as? String, "r1")
    }

    func testListSendsConfirmOnlyWithTheSellersConfirmation() async throws {
        StubProtocol.answer(.init(status: 200, body: "{}"))
        try await api.listOnMarketplace("a", marketplace: "ebay", revisionID: "r1",
                                        confirmation: .unitTestOnly(.list, ["ebay"]))
        let sent = try XCTUnwrap(StubProtocol.requests.first)
        XCTAssertEqual(sent.url?.path, "/api/conversations/a/native-marketplaces/ebay/list")
        XCTAssertEqual(sent.json?["confirm"] as? Bool, true)
        XCTAssertEqual(sent.json?["revision_id"] as? String, "r1")
    }

    func testAConfirmationForAnotherMarketplaceOrActionSendsNothing() async {
        let api = self.api!
        StubProtocol.answer(.init(status: 200, body: "{}"))
        await Self.assertRefused { try await api.listOnMarketplace("a", marketplace: "poshmark", revisionID: "r1",
                                                                   confirmation: .unitTestOnly(.list, ["ebay"])) }
        await Self.assertRefused { try await api.updateOnMarketplace("a", marketplace: "ebay", revisionID: "r1",
                                                                     confirmation: .unitTestOnly(.list, ["ebay"])) }
        await Self.assertRefused { _ = try await api.delist("a", marketplaces: ["ebay", "depop"],
                                                            confirmation: .unitTestOnly(.delist, ["ebay"])) }
        await Self.assertRefused { _ = try await api.delist("a", marketplaces: [],
                                                            confirmation: .unitTestOnly(.delist, ["ebay"])) }
        XCTAssertTrue(StubProtocol.requests.isEmpty, "Nothing reaches the server without a matching confirmation")
    }

    func testDelistNamesEachConfirmedMarketplace() async throws {
        StubProtocol.answer(.init(status: 200, body: "{}"))
        _ = try await api.delist("a", marketplaces: ["ebay", "depop"], confirmation: .unitTestOnly(.delist, ["depop", "ebay"]))
        let sent = try XCTUnwrap(StubProtocol.requests.first)
        XCTAssertEqual(sent.json?["marketplaces"] as? [String], ["ebay", "depop"])
        XCTAssertEqual(sent.json?["confirm"] as? Bool, true)
    }

    func testScheduleSendsTheConfirmedEbayRateOnlyWithEbay() async throws {
        let answer = #"{"ready_to_list":true,"scheduled_marketplaces":["ebay"]}"#
        StubProtocol.answer(.init(status: 200, body: answer), .init(status: 200, body: answer))
        let at = Date(timeIntervalSinceNow: 3600)
        _ = try await api.scheduleDraft("a", at: at, marketplaces: ["ebay"],
                                        confirmation: .unitTestOnly(.schedule, ["ebay"], ebayAdRate: "7.5"))
        _ = try await api.scheduleDraft("a", at: at, marketplaces: ["poshmark"],
                                        confirmation: .unitTestOnly(.schedule, ["poshmark", "ebay"], ebayAdRate: "7.5"))
        let sent = StubProtocol.requests
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(sent.first?.url?.path, "/api/conversations/a/schedule")
        XCTAssertEqual(sent.first?.json?["confirm"] as? Bool, true)
        XCTAssertEqual(sent.first?.json?["confirmed_ebay_ad_rate"] as? String, "7.5")
        XCTAssertNil(sent.last?.json?["confirmed_ebay_ad_rate"] as? String, "A schedule without eBay sends no rate")
    }

    func testConfirmationCoversOnlyWhatWasConfirmed() {
        let confirmed = SellerConfirmation.unitTestOnly(.delist, ["ebay", "depop"])
        XCTAssertTrue(confirmed.covers(.delist, ["depop"]))
        XCTAssertTrue(confirmed.covers(.delist, ["ebay", "depop"]))
        XCTAssertFalse(confirmed.covers(.delist, ["mercari"]))
        XCTAssertFalse(confirmed.covers(.list, ["ebay"]))
        XCTAssertFalse(confirmed.covers(.delist, []))
    }

    // MARK: Expired sign-in (401)

    func testRefusedReadRenewsTheSignInAndRetriesOnce() async throws {
        StubProtocol.answer(.init(status: 401, body: #"{"detail":"A valid seller session is required"}"#),
                            .init(status: 200, body: "[]"))
        let rows = try await api.listings()
        XCTAssertEqual(rows.count, 0)
        XCTAssertEqual(signIn.refreshCount, 1)
        XCTAssertEqual(signIn.signOutCount, 0)
        let sent = StubProtocol.requests
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(sent.last?.value(forHTTPHeaderField: "Authorization"), "Bearer token-2")
    }

    func testRefusedWriteRenewsButIsNotSentAgain() async {
        let api = self.api!
        StubProtocol.answer(.init(status: 401, body: #"{"detail":"A valid seller session is required"}"#),
                            .init(status: 200, body: "{}"))
        await Self.assertMessage(APIError.signInRenewed) { try await api.rename("a", title: "New") }
        XCTAssertEqual(StubProtocol.requests.count, 1, "A write may already have run, so it is never repeated")
        XCTAssertEqual(signIn.refreshCount, 1)
        XCTAssertEqual(signIn.signOutCount, 0)
    }

    func testASignInTheServerRefusesToRenewSignsOut() async {
        let api = self.api!
        signIn.refreshFailure = SignInRejected()
        StubProtocol.answer(.init(status: 401, body: #"{"detail":"A valid seller session is required"}"#))
        await Self.assertMessage(APIError.signInEnded) { _ = try await api.listings() }
        XCTAssertEqual(signIn.signOutCount, 1)
        XCTAssertEqual(StubProtocol.requests.count, 1)
    }

    func testARenewalTheSignInServerFailedKeepsTheSignIn() async {
        let api = self.api!
        signIn.refreshFailure = SignInServerFailed()
        StubProtocol.answer(.init(status: 401, body: #"{"detail":"A valid seller session is required"}"#))
        await Self.assertMessage(APIError.signInNotRenewed) { _ = try await api.listings() }
        XCTAssertEqual(signIn.signOutCount, 0, "A 5xx or rate limit from the sign-in server must not delete the saved sign-in")
    }

    func testAnExpiredTokenTheServerRefusesSignsOutBeforeSending() async {
        let api = self.api!
        signIn.accessFailure = SignInRejected()
        StubProtocol.answer(.init(status: 200, body: "[]"))
        await Self.assertMessage(APIError.signInEnded) { _ = try await api.listings() }
        XCTAssertEqual(signIn.signOutCount, 1)
        XCTAssertEqual(StubProtocol.requests.count, 0)
    }

    func testAnExpiredTokenThatCouldntBeRenewedKeepsTheSignIn() async {
        let api = self.api!
        signIn.accessFailure = SignInServerFailed()
        StubProtocol.answer(.init(status: 200, body: "[]"))
        await Self.assertMessage(APIError.signInNotRenewed) { _ = try await api.listings() }
        XCTAssertEqual(signIn.signOutCount, 0)
        XCTAssertEqual(StubProtocol.requests.count, 0)
    }

    func testOfflineRenewalKeepsTheSellerSignedIn() async {
        signIn.refreshFailure = URLError(.notConnectedToInternet)
        StubProtocol.answer(.init(status: 401, body: #"{"detail":"A valid seller session is required"}"#))
        do {
            _ = try await api.listings()
            XCTFail("Expected an error")
        } catch {
            XCTAssertEqual(signIn.signOutCount, 0)
        }
    }

    func testAFreshTokenRefusedAgainSignsOut() async {
        let api = self.api!
        StubProtocol.answer(.init(status: 401, body: #"{"detail":"A verified seller session is required"}"#))
        await Self.assertMessage(APIError.signInEnded) { _ = try await api.listings() }
        XCTAssertEqual(signIn.refreshCount, 1)
        XCTAssertEqual(signIn.signOutCount, 1)
        XCTAssertEqual(StubProtocol.requests.count, 2)
    }

    func testAMarketplaces401KeepsItsMessageAndTheSignIn() async {
        let api = self.api!
        StubProtocol.answer(.init(status: 401, body: #"{"detail":"eBay signed Anteroom out. Reconnect eBay in Settings → Connections."}"#))
        await Self.assertMessage("eBay signed Anteroom out. Reconnect eBay in Settings → Connections.") {
            _ = try await api.searchEbayCategories("shirt")
        }
        XCTAssertEqual(signIn.refreshCount, 0)
        XCTAssertEqual(signIn.signOutCount, 0)
    }

    // MARK: Runtime & Sign-out

    func testRuntimeIsAskedOnceForScreensOpeningTogether() async throws {
        let api = self.api!
        StubProtocol.answer(.init(status: 200, body: #"{"mode":"hosted","views":["assistant"],"features":["generation"],"marketplace_forms":["ebay"],"action_marketplaces":["ebay","etsy"]}"#))
        async let first = api.runtime()
        async let second = api.runtime()
        let (a, b) = try await (first, second)
        XCTAssertEqual(a, b)
        XCTAssertEqual(a.actionMarketplaces, ["ebay", "etsy"])
        XCTAssertEqual(StubProtocol.requests.count, 1)
        _ = try await api.runtime(fresh: true)
        XCTAssertEqual(StubProtocol.requests.count, 2)
        await api.forgetSeller()
        _ = try await api.runtime()
        XCTAssertEqual(StubProtocol.requests.count, 3)
    }

    func testSignOutReplacesURLSessionWithoutBreakingNextSignIn() async throws {
        let before = api.urlSession
        await api.forgetSeller()
        let after = api.urlSession
        XCTAssertTrue(before !== after, "Sign-out invalidates the old URLSession and creates a fresh one")
        StubProtocol.answer(.init(status: 200, body: "[]"))
        let rows = try await api.listings()
        XCTAssertTrue(rows.isEmpty)
        XCTAssertEqual(StubProtocol.requests.count, 1)
    }

    func testSignOutDuringTokenAcquisitionCancelsWrite() async throws {
        let pause = ReadRetryPause()
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StubProtocol.self]
        let authorization = APIAuthorization(
            accessToken: {
                await pause.sleep()
                return "retired-token"
            },
            refreshedToken: { "unexpected-refresh" },
            signedOut: {})
        let client = AnteroomAPI(baseURL: URL(string: "https://anteroom.test")!,
                                 auth: authorization, configuration: configuration)
        StubProtocol.answer(.init(status: 200, body: "{}"))
        let write = Task { try await client.deleteAccount() }
        await pause.waitUntilSleeping()
        await client.forgetSeller()
        await pause.resume()
        do {
            try await write.value
            XCTFail("A write authorized under a retired session must be cancelled")
        } catch is CancellationError {
            // The token arrived after sign-out retired its transport session.
        }
        XCTAssertTrue(StubProtocol.requests.isEmpty, "The retired token must never reach the network")
    }

    @MainActor
    func testOlderInventoryRetryCannotOverwriteNewerReload() async {
        let pause = ReadRetryPause()
        var retry = TestClock().retry
        retry.sleep = { _ in await pause.sleep() }
        let model = InventoryModel(api: StubSignIn().api(readRetry: retry))
        StubProtocol.answer([{ request in
            guard request.url?.path == "/api/conversations" else { return .init(status: 404, body: "") }
            let count = StubProtocol.requests.filter { $0.url?.path == "/api/conversations" }.count
            if count == 1 { return .init(status: 503, body: "") }
            let id = count == 2 ? "new" : "old"
            return .init(status: 200, body: """
            [{"id":"\(id)","title":"Shirt","status":"draft","created_at":"","updated_at":""}]
            """)
        }])
        let older = Task { await model.reload() }
        await pause.waitUntilSleeping()
        await model.reload()
        XCTAssertFalse(model.isLoading)
        XCTAssertEqual(model.listings.map(\.id), ["new"])
        await pause.resume()
        await older.value
        XCTAssertEqual(model.listings.map(\.id), ["new"])
    }

    func testSignOutStopsSleepingExportAndAllowsNextSellerExport() async throws {
        let pause = ReadRetryPause()
        var retry = TestClock().retry
        retry.sleep = { _ in await pause.sleep() }
        let client = signIn.api(readRetry: retry)
        let filename = "export-\(UUID().uuidString).csv"
        let file = AnteroomAPI.exportsDirectory.appending(path: filename)
        defer { try? FileManager.default.removeItem(at: file) }
        StubProtocol.answer(.init(status: 503, body: ""), .init(status: 200, body: "sku\nold-seller"))
        let export = Task { try await client.exportCSV("api/inventory/export", filename: filename) }
        await pause.waitUntilSleeping()
        await client.forgetSeller()
        await pause.resume()
        do {
            _ = try await export.value
            XCTFail("A retired seller's export must be cancelled")
        } catch is CancellationError {
            // Expected even though the caller's Task itself was not cancelled.
        }
        XCTAssertEqual(StubProtocol.requests.count, 1, "The captured bearer token must not be retried")
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.path))

        StubProtocol.answer(.init(status: 200, body: "sku\nnew-seller"))
        let next = try await client.exportCSV("api/inventory/export", filename: filename)
        XCTAssertEqual(try String(contentsOf: next, encoding: .utf8), "sku\nnew-seller")
        await client.forgetSeller()
        XCTAssertFalse(FileManager.default.fileExists(atPath: next.path))
    }

    func testServerDateParsesStandardAndFractionalISO8601() throws {
        let whole = try XCTUnwrap(ServerDate.parse("2026-11-01T10:00:00Z"))
        let bare = try XCTUnwrap(ServerDate.parse("2026-11-01T10:00:00"))
        let fractional = try XCTUnwrap(ServerDate.parse("2026-11-01T10:00:00.250000Z"))
        let bareFractional = try XCTUnwrap(ServerDate.parse("2026-11-01T10:00:00.250000"))
        let offset = try XCTUnwrap(ServerDate.parse("2026-11-01T05:00:00-05:00"))
        let offsetFractional = try XCTUnwrap(ServerDate.parse("2026-11-01T05:00:00.250-05:00"))

        XCTAssertEqual(whole, bare)
        XCTAssertEqual(whole, offset)
        XCTAssertEqual(fractional, bareFractional)
        XCTAssertEqual(fractional, offsetFractional)
        XCTAssertEqual(fractional.timeIntervalSince(whole), 0.25, accuracy: 0.0001)
        XCTAssertNil(ServerDate.parse(nil))
        XCTAssertNil(ServerDate.parse(""))
        XCTAssertNil(ServerDate.parse("not-a-date"))
    }

    // MARK: Helpers

    private static func assertMessage(_ expected: String, file: StaticString = #filePath, line: UInt = #line,
                                      _ work: () async throws -> Void) async {
        do {
            try await work()
            XCTFail("Expected an error", file: file, line: line)
        } catch {
            XCTAssertEqual(error.localizedDescription, expected, file: file, line: line)
        }
    }

    private static func assertRefused(file: StaticString = #filePath, line: UInt = #line, _ work: () async throws -> Void) async {
        do {
            try await work()
            XCTFail("Expected the client to refuse", file: file, line: line)
        } catch let error as APIError {
            XCTAssertEqual(error.status, 0, file: file, line: line)
            XCTAssertTrue(error.message.hasPrefix("Nothing was sent."), file: file, line: line)
        } catch {
            XCTFail("Unexpected \(error)", file: file, line: line)
        }
    }
}

/// Holds retry backoff across other operations without wall-clock timing assumptions.
private actor ReadRetryPause {
    private var sleeping = false
    private var observer: CheckedContinuation<Void, Never>?
    private var sleeper: CheckedContinuation<Void, Never>?

    func sleep() async {
        await withCheckedContinuation { continuation in
            sleeper = continuation
            sleeping = true
            observer?.resume()
            observer = nil
        }
    }

    func waitUntilSleeping() async {
        if sleeping { return }
        await withCheckedContinuation { observer = $0 }
    }

    func resume() {
        sleeper?.resume()
        sleeper = nil
    }
}

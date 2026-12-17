import XCTest
@testable import Anteroom

final class PushNotificationAPITests: XCTestCase {
    private var api: AnteroomAPI!

    override func setUp() {
        super.setUp()
        api = StubSignIn().api()
    }

    func testPushSettingsDecodeAndSavePreferences() async throws {
        StubProtocol.answer(.init(status: 200, body: #"""
            {"preferences":{"enabled":true,"kinds":{"item_sold":true}},"device_count":1,"sending_available":true}
            """#))
        let settings = try await api.sellerPushSettings()
        XCTAssertTrue(settings.preferences.enabled)
        XCTAssertEqual(settings.preferences.kinds?["item_sold"], true)
        XCTAssertEqual(settings.deviceCount, 1)
        XCTAssertTrue(settings.sendingAvailable)
        let read = try XCTUnwrap(StubProtocol.requests.last)
        XCTAssertEqual(read.httpMethod, "GET")
        XCTAssertEqual(read.url?.path, "/api/settings/push-notifications")

        StubProtocol.answer(.init(status: 200, body: #"""
            {"preferences":{"enabled":false,"kinds":{"item_sold":true}},"device_count":1,"sending_available":true}
            """#))
        let saved = try await api.saveSellerPushSettings(SellerPushPreferences(enabled: true, kinds: ["item_sold": true]))
        XCTAssertFalse(saved.preferences.enabled)
        let write = try XCTUnwrap(StubProtocol.requests.last)
        XCTAssertEqual(write.httpMethod, "PUT")
        XCTAssertEqual(write.url?.path, "/api/settings/push-notifications")
        XCTAssertEqual(write.json?["enabled"] as? Bool, true)
        XCTAssertEqual((write.json?["kinds"] as? [String: Bool])?["item_sold"], true)
    }

    func testDeviceRegistrationAndRemovalSendOnlyTheTokenAndPlatform() async throws {
        let token = String(repeating: "a", count: 16)
        StubProtocol.answer(.init(status: 200, body: #"{"registered":true,"device_count":1,"removed":false}"#))
        let registered = try await api.registerPushDevice(token: token)
        XCTAssertTrue(registered.registered)
        XCTAssertEqual(registered.deviceCount, 1)
        let post = try XCTUnwrap(StubProtocol.requests.last)
        XCTAssertEqual(post.httpMethod, "POST")
        XCTAssertEqual(post.url?.path, "/api/settings/push-notifications/devices")
        XCTAssertEqual(post.json?["token"] as? String, token)
        XCTAssertEqual(post.json?["platform"] as? String, "ios")
        XCTAssertEqual(post.json?.count, 2)

        StubProtocol.answer(.init(status: 200, body: #"{"registered":false,"device_count":0,"removed":true}"#))
        let removed = try await api.unregisterPushDevice(token: token)
        XCTAssertFalse(removed.registered)
        XCTAssertTrue(removed.removed)
        let delete = try XCTUnwrap(StubProtocol.requests.last)
        XCTAssertEqual(delete.httpMethod, "DELETE")
        XCTAssertEqual(delete.url?.path, "/api/settings/push-notifications/devices")
        XCTAssertEqual(delete.json?["token"] as? String, token)
        XCTAssertEqual(delete.json?["platform"] as? String, "ios")
    }

    func testSendTestPushReportsAcceptedDevices() async throws {
        StubProtocol.answer(.init(status: 200, body: #"{"accepted":true,"devices":2}"#))
        let result = try await api.sendSellerPushTest()
        XCTAssertTrue(result.accepted)
        XCTAssertEqual(result.devices, 2)
        let request = try XCTUnwrap(StubProtocol.requests.last)
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/api/settings/push-notifications/test")
    }
}

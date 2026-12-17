import Foundation

@main
struct PushNotificationTests {
    static func main() throws {
        let decoder = JSONDecoder()
        let settings = try decoder.decode(SellerPushSettings.self, from: Data(#"""
            {"preferences":{"enabled":true,"kinds":{"item_sold":true,"return_review":true}},"device_count":2,"sending_available":true}
            """#.utf8))
        precondition(settings.preferences.enabled)
        precondition(settings.preferences.kinds?["item_sold"] == true)
        precondition(settings.preferences.kinds?["return_review"] == true)
        precondition(settings.deviceCount == 2 && settings.sendingAvailable)
        let empty = try decoder.decode(SellerPushPreferences.self, from: Data("{}".utf8))
        precondition(!empty.enabled && empty.kinds == nil)

        var preferences = SellerPushPreferences()
        preferences.enabled = true
        preferences.kinds = ["item_sold": true, "return_review": true]
        let encoded = try JSONEncoder().encode(preferences)
        let body = try JSONSerialization.jsonObject(with: encoded) as? [String: Any]
        precondition(body?["enabled"] as? Bool == true)
        precondition((body?["kinds"] as? [String: Bool])?["return_review"] == true)
        let reopened = try decoder.decode(SellerPushPreferences.self, from: encoded)
        precondition(reopened == preferences)

        let device = SellerPushDeviceInput(
            token: PushDeviceToken.hex(from: Data([0x0a, 0xff]) + Data(repeating: 0x01, count: 30))
        )
        do {
            let data = try JSONEncoder().encode(device)
            let json = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            precondition(json?["platform"] as? String == "ios")
            precondition((json?["token"] as? String)?.hasPrefix("0aff") == true)
        }
        let result = try decoder.decode(SellerPushDeviceResult.self, from: Data(#"{"registered":true,"device_count":1}"#.utf8))
        precondition(result.registered && result.deviceCount == 1 && !result.removed)

        let token = String(repeating: "a", count: 16)
        precondition(PushDeviceToken.hex(from: Data([0x0a, 0xff])) == "0aff")
        precondition(PushDeviceToken.normalized(token.uppercased()) == token)
        precondition(PushDeviceToken.normalized("not-a-token") == nil)
        precondition(PushNotificationPolicy.canRegister(preferencesEnabled: true, permissionGranted: true))
        precondition(!PushNotificationPolicy.canRegister(preferencesEnabled: false, permissionGranted: true))
        precondition(!PushNotificationPolicy.canRegister(preferencesEnabled: true, permissionGranted: false))
        precondition(PushNotificationPolicy.shouldRequestToken(
            preferencesEnabled: true, permissionGranted: true, storedToken: nil))
        precondition(!PushNotificationPolicy.shouldRequestToken(
            preferencesEnabled: true, permissionGranted: true, storedToken: token))
        precondition(PushNotificationPolicy.shouldUnregisterOnPermissionLoss(
            storedToken: token, permissionGranted: false))
        precondition(!PushNotificationPolicy.shouldUnregisterOnPermissionLoss(
            storedToken: nil, permissionGranted: false))
        precondition(PushNotificationPolicy.shouldUnregisterOnSignOut(storedToken: token))
        precondition(PushNotificationPolicy.shouldSendToken(
            preferencesEnabled: true, permissionGranted: true, token: token))
        precondition(!PushNotificationPolicy.shouldSendToken(
            preferencesEnabled: false, permissionGranted: true, token: token))
        precondition(PushNotificationPolicy.shouldRefreshRemoteRegistration(
            preferencesEnabled: true, permissionGranted: true))
        precondition(!PushNotificationPolicy.shouldRefreshRemoteRegistration(
            preferencesEnabled: false, permissionGranted: true))
        precondition(PushNotificationPolicy.tokenCleanupSucceeded(errorStatus: nil))
        precondition(PushNotificationPolicy.tokenCleanupSucceeded(errorStatus: 404))
        precondition(!PushNotificationPolicy.tokenCleanupSucceeded(errorStatus: 401))
        precondition(!PushNotificationPolicy.tokenCleanupSucceeded(errorStatus: 503))

        precondition(PushDeepLink(userInfo: [
            "kind": "item_sold", "view": "listings", "conversation_id": "item-1",
        ]) == PushDeepLink(kind: "item_sold", destination: .listings(conversationID: "item-1")))
        precondition(PushDeepLink(userInfo: [
            "kind": "pending_approval", "view": "automations",
            "approval_id": "approval-1", "conversation_id": "item-4",
        ]) == PushDeepLink(kind: "pending_approval", destination: .automations(
            conversationID: "item-4", approvalID: "approval-1")))
        precondition(PushDeepLink(userInfo: [
            "kind": "expired_session", "view": "settings", "settings_section": "connections",
        ]) == PushDeepLink(kind: "expired_session", destination: .settings(section: "connections")))
        precondition(PushDeepLink(userInfo: ["view": "today"]) == PushDeepLink(destination: .today))
        precondition(PushDeepLink(userInfo: [
            "kind": "buyer_offer", "view": "inbox", "thread_id": "thread-1",
        ]) == PushDeepLink(kind: "buyer_offer", destination: .today))
        precondition(PushDeepLink(url: URL(string: "anteroom://inbox/thread-1")!) == PushDeepLink(
            destination: .today))
        precondition(PushDeepLink(userInfo: ["view": "unknown"]) == nil)
        precondition(PushDeepLink(userInfo: ["kind": "item_sold"]) == nil)
        precondition(PushDeepLink(userInfo: [
            "view": " listings ", "conversation_id": "  item-1 ",
        ]) == PushDeepLink(destination: .listings(conversationID: "item-1")))

        precondition(PushDeepLink(url: URL(string: "anteroom://listings/item-1")!) == PushDeepLink(
            destination: .listings(conversationID: "item-1")))
        precondition(PushDeepLink(url: URL(string: "anteroom://settings/connections")!) == PushDeepLink(
            destination: .settings(section: "connections")))
        precondition(PushDeepLink(url: URL(string: "anteroom://login-callback")!) == nil)
        print("Push notification contracts, registration policy and deep-link routing passed")
    }
}

import Foundation

enum PushDeviceToken {
    /// APNs hands the app bytes; the API stores the lowercase hex token.
    static func hex(from data: Data) -> String {
        data.map { String(format: "%02x", $0) }.joined()
    }

    static func normalized(_ raw: String) -> String? {
        let value = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard value.count >= 16, value.count <= 256, value.allSatisfy(\.isHexDigit) else { return nil }
        return value
    }
}

enum PushNotificationPolicy {
    /// Registering an APNs token requires both the seller's server preference and
    /// iOS notification permission.
    static func canRegister(preferencesEnabled: Bool, permissionGranted: Bool) -> Bool {
        preferencesEnabled && permissionGranted
    }

    /// A failed settings load leaves the preference unknown. Revoked permission still requires cleanup.
    static func shouldUnregister(preferencesEnabled: Bool?, permissionGranted: Bool, hasToken: Bool) -> Bool {
        hasToken && (!permissionGranted || preferencesEnabled == false)
    }

    static func shouldSendToken(
        preferencesEnabled: Bool, permissionGranted: Bool, token: String?
    ) -> Bool {
        guard canRegister(preferencesEnabled: preferencesEnabled, permissionGranted: permissionGranted) else {
            return false
        }
        return PushDeviceToken.normalized(token ?? "") != nil
    }

    /// A cleanup request counts as removed only when the server confirmed it or
    /// the device was already gone. An expired session cannot confirm removal,
    /// so the local token stays for the next signed-in cleanup attempt.
    static func tokenCleanupSucceeded(errorStatus: Int?) -> Bool {
        errorStatus == nil || errorStatus == 404
    }
}

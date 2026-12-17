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

    static func shouldRequestToken(
        preferencesEnabled: Bool, permissionGranted: Bool, storedToken: String?
    ) -> Bool {
        canRegister(preferencesEnabled: preferencesEnabled, permissionGranted: permissionGranted)
            && PushDeviceToken.normalized(storedToken ?? "") == nil
    }

    /// Registering for remote notifications must also refresh a token that may
    /// have rotated or been removed by APNs.
    static func shouldRefreshRemoteRegistration(preferencesEnabled: Bool, permissionGranted: Bool) -> Bool {
        canRegister(preferencesEnabled: preferencesEnabled, permissionGranted: permissionGranted)
    }

    static func shouldUnregisterOnPermissionLoss(storedToken: String?, permissionGranted: Bool) -> Bool {
        PushDeviceToken.normalized(storedToken ?? "") != nil && !permissionGranted
    }

    static func shouldUnregisterOnSignOut(storedToken: String?) -> Bool {
        PushDeviceToken.normalized(storedToken ?? "") != nil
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

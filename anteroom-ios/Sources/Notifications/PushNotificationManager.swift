import Foundation
import Observation
import UIKit
import UserNotifications

/// Registers this iPhone's APNs token only after the seller turns push on, and
/// removes it on sign-out or when iOS notification permission is revoked.
@MainActor
@Observable
final class PushNotificationManager {
    static let shared = PushNotificationManager()

    private static let tokenKey = "anteroom.pushDeviceToken"

    private(set) var registeredDeviceCount: Int?
    private(set) var serverEnabled = false
    private(set) var lastError: String?
    private var api: AnteroomAPI?
    private var tokenTask: Task<Void, Never>?

    var storedToken: String? {
        PushDeviceToken.normalized(UserDefaults.standard.string(forKey: Self.tokenKey) ?? "")
    }

    func attach(api: AnteroomAPI?) {
        self.api = api
    }

    func apply(settings: SellerPushSettings) {
        serverEnabled = settings.preferences.enabled ?? false
        registeredDeviceCount = settings.deviceCount
    }

    func authorizationStatus() async -> UNAuthorizationStatus {
        await UNUserNotificationCenter.current().notificationSettings().authorizationStatus
    }

    func permissionGranted() async -> Bool {
        switch await authorizationStatus() {
        case .authorized, .provisional, .ephemeral: true
        default: false
        }
    }

    func requestAuthorization() async -> Bool {
        let center = UNUserNotificationCenter.current()
        let settings = await center.notificationSettings()
        switch settings.authorizationStatus {
        case .authorized, .provisional, .ephemeral:
            return true
        case .notDetermined:
            do {
                return try await center.requestAuthorization(options: [.alert, .sound, .badge])
            } catch {
                lastError = error.localizedDescription
                return false
            }
        default:
            return false
        }
    }

    /// Called after the seller saves push notifications as on.
    func activate(api: AnteroomAPI) async {
        self.api = api
        serverEnabled = true
        guard await requestAuthorization() else {
            lastError = "Allow notifications in iPhone Settings to turn on push notifications."
            return
        }
        lastError = nil
        UIApplication.shared.registerForRemoteNotifications()
    }

    /// Called after the seller saves push notifications as off.
    func deactivate(api: AnteroomAPI) async {
        self.api = api
        serverEnabled = false
        _ = await unregisterStoredToken(api: api)
    }

    /// Loads preferences and reconciles this device: remove the token when push is
    /// off or permission was revoked; refresh the APNs token when it may be missing.
    func refresh(api: AnteroomAPI) async {
        self.api = api
        let loaded: SellerPushSettings?
        do {
            loaded = try await api.sellerPushSettings()
        } catch {
            loaded = nil
        }
        if let loaded { apply(settings: loaded) }
        let granted = await permissionGranted()
        if storedToken != nil {
            if !granted || (loaded != nil && !serverEnabled) {
                _ = await unregisterStoredToken(api: api)
                return
            }
        }
        guard loaded != nil, serverEnabled, granted else { return }
        if PushNotificationPolicy.shouldRefreshRemoteRegistration(
            preferencesEnabled: serverEnabled, permissionGranted: granted
        ) {
            UIApplication.shared.registerForRemoteNotifications()
        }
    }

    func didRegister(deviceToken: Data) {
        let token = PushDeviceToken.normalized(PushDeviceToken.hex(from: deviceToken))
        guard serverEnabled, let token, PushNotificationPolicy.shouldSendToken(
            preferencesEnabled: serverEnabled, permissionGranted: true, token: token
        ) else { return }
        UserDefaults.standard.set(token, forKey: Self.tokenKey)
        tokenTask?.cancel()
        tokenTask = Task { [weak self] in
            guard let self, let api = self.api else { return }
            let granted = await self.permissionGranted()
            guard PushNotificationPolicy.shouldSendToken(
                preferencesEnabled: self.serverEnabled, permissionGranted: granted, token: token
            ) else { return }
            do {
                let result = try await api.registerPushDevice(token: token)
                try Task.checkCancellation()
                self.registeredDeviceCount = result.deviceCount
                self.lastError = nil
            } catch {
                // Keep the token so the next foreground registration retries it.
                if !Task.isCancelled { self.lastError = error.localizedDescription }
            }
        }
    }

    func didFailToRegister(error _: Error) {
        guard serverEnabled else { return }
        lastError = "This iPhone could not register for notifications. Check Settings → Notifications."
    }

    /// Sign-out and account deletion: remove this device's token from the seller's account.
    @discardableResult
    func forgetSeller(api: AnteroomAPI?) async -> Bool {
        tokenTask?.cancel()
        tokenTask = nil
        if let token = storedToken {
            if let api {
                var status: Int?
                var confirmed = false
                do {
                    confirmed = try await removeTokenForServer(token, api: api)
                } catch let error as APIError {
                    status = error.status
                } catch {
                    status = 0
                }
                guard confirmed || (status != nil && PushNotificationPolicy.tokenCleanupSucceeded(errorStatus: status)) else {
                    UIApplication.shared.unregisterForRemoteNotifications()
                    lastError = "Could not remove this iPhone from push notifications. Check your connection, then sign out again."
                    return false
                }
            }
        }
        UIApplication.shared.unregisterForRemoteNotifications()
        UserDefaults.standard.removeObject(forKey: Self.tokenKey)
        serverEnabled = false
        registeredDeviceCount = 0
        self.api = nil
        lastError = nil
        return true
    }

    private func unregisterStoredToken(api: AnteroomAPI?) async -> Bool {
        guard let token = storedToken else { return true }
        if let api {
            do {
                guard try await removeTokenForServer(token, api: api) else {
                    lastError = "Could not remove this iPhone from push notifications."
                    return false
                }
                UIApplication.shared.unregisterForRemoteNotifications()
                UserDefaults.standard.removeObject(forKey: Self.tokenKey)
                return true
            } catch let error as APIError where PushNotificationPolicy.tokenCleanupSucceeded(errorStatus: error.status) {
                UIApplication.shared.unregisterForRemoteNotifications()
                UserDefaults.standard.removeObject(forKey: Self.tokenKey)
                return true
            } catch {
                lastError = error.localizedDescription
                return false
            }
        }
        UIApplication.shared.unregisterForRemoteNotifications()
        UserDefaults.standard.removeObject(forKey: Self.tokenKey)
        return true
    }

    /// Confirms server-side removal. A stale token from an earlier signed-out
    /// account on this phone is first claimed for the current seller (the same
    /// ownership takeover registration uses) and then removed.
    private func removeTokenForServer(_ token: String, api: AnteroomAPI) async throws -> Bool {
        let result = try await api.unregisterPushDevice(token: token)
        registeredDeviceCount = result.deviceCount
        if result.removed { return true }
        _ = try await api.registerPushDevice(token: token)
        let confirmed = try await api.unregisterPushDevice(token: token)
        registeredDeviceCount = confirmed.deviceCount
        return confirmed.removed
    }
}

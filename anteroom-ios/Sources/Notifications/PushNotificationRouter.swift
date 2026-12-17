import Foundation
import Observation

/// A tap on a push notification opens one destination. The request id lets the
/// tab and its destination react once, even when the app was not running yet.
@MainActor
@Observable
final class PushNotificationRouter {
    struct Request: Equatable, Sendable {
        let id: Int
        let link: PushDeepLink
    }

    static let shared = PushNotificationRouter()

    private(set) var request: Request?
    private var nextID = 0

    func open(_ link: PushDeepLink) {
        nextID += 1
        request = Request(id: nextID, link: link)
    }

    func open(userInfo: [AnyHashable: Any]) {
        guard let link = PushDeepLink(userInfo: userInfo) else { return }
        open(link)
    }
}

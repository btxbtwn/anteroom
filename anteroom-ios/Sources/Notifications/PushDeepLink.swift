import Foundation

/// Where a push notification opens in the app. The payload carries only routing
/// fields, never buyer details or message text.
struct PushDeepLink: Equatable, Sendable {
    enum Destination: Equatable, Sendable {
        case listings(conversationID: String?)
        case automations(conversationID: String?, approvalID: String?)
        case settings(section: String?)
        case today
    }

    let kind: String?
    let destination: Destination

    init(kind: String? = nil, destination: Destination) {
        self.kind = kind
        self.destination = destination
    }

    init?(userInfo: [AnyHashable: Any]) {
        func text(_ key: String) -> String? {
            guard let value = userInfo[key] else { return nil }
            guard let raw = value as? String else { return nil }
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            return trimmed.isEmpty ? nil : trimmed
        }
        guard let view = text("view")?.lowercased() else { return nil }
        let conversationID = text("conversation_id")
        let approvalID = text("approval_id")
        switch view {
        case "listings":
            destination = .listings(conversationID: conversationID)
        case "automations":
            destination = .automations(conversationID: conversationID, approvalID: approvalID)
        case "settings":
            destination = .settings(section: text("settings_section")?.lowercased())
        case "today":
            destination = .today
        case "inbox":
            destination = .today
        default:
            return nil
        }
        kind = text("kind")
    }

    init?(url: URL) {
        guard url.scheme?.lowercased() == "anteroom", let host = url.host?.lowercased() else { return nil }
        let parts = url.pathComponents.filter { $0 != "/" && !$0.isEmpty }
        let first = parts.first
        switch host {
        case "listings", "inventory":
            destination = .listings(conversationID: first)
        case "automations":
            destination = .automations(conversationID: nil, approvalID: first)
        case "settings":
            destination = .settings(section: first?.lowercased())
        case "today":
            destination = .today
        case "inbox":
            destination = .today
        default:
            return nil
        }
        kind = nil
    }
}

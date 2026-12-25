import Foundation

struct OptionPage: Sendable {
    let rows: [String]
    let more: Bool
}

struct OptionIndex: Sendable {
    private let options: [String]
    private let names: [String]
    private let values: Set<String>
    private let folded: Set<String>
    private let locale: Locale

    init(_ options: [String]) {
        let locale = Locale.current
        self.locale = locale
        self.options = options
        names = options.map { $0.folding(options: .caseInsensitive, locale: locale) }
        values = Set(options)
        folded = Set(names)
    }

    static func build(_ options: [String]) async -> Self { Self(options) }

    func contains(_ value: String) -> Bool { values.contains(value) }

    func hasName(_ text: String) -> Bool {
        folded.contains(text.folding(options: .caseInsensitive, locale: locale))
    }

    func matches(_ text: String, limit: Int, debounce: Bool = false) async throws -> OptionPage {
        let query = text.trimmingCharacters(in: .whitespaces).folding(options: .caseInsensitive, locale: locale)
        if query.isEmpty { return OptionPage(rows: Array(options.prefix(limit)), more: options.count > limit) }
        if debounce && options.count > 100 { try await Task.sleep(for: .milliseconds(180)) }
        try Task.checkCancellation()
        var rows: [String] = []
        for i in names.indices {
            if i.isMultiple(of: 256) { try Task.checkCancellation() }
            if names[i].contains(query) {
                if rows.count == limit { return OptionPage(rows: rows, more: true) }
                rows.append(options[i])
            }
        }
        return OptionPage(rows: rows, more: false)
    }
}

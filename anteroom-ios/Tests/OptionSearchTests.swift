import Foundation

@main
struct OptionSearchTests {
    static func main() async throws {
        let names = (0..<28_853).map { "Brand \($0)" } + ["Straße"]
        let index = OptionIndex(names)
        precondition(index.contains("Brand 3") && !index.contains("brand 3"))
        precondition(index.hasName("BRAND 3") && !index.hasName("custom"))
        let first = try await index.matches("", limit: 100)
        precondition(first.rows == Array(names.prefix(100)) && first.more)
        let next = try await index.matches("  bRAND 1 ", limit: 200)
        precondition(next.rows == Array(names.filter { $0.contains("Brand 1") }.prefix(200)) && next.more)
        let last = try await index.matches("28852", limit: 100)
        precondition(last.rows == ["Brand 28852"] && !last.more)
        let exact = try await OptionIndex(["B", "A"]).matches(" ", limit: 2)
        precondition(exact.rows == ["B", "A"] && !exact.more)
        let cancelled = Task { try await index.matches("zz", limit: 100, debounce: true) }
        cancelled.cancel()
        do {
            _ = try await cancelled.value
            fatalError("Cancelled searches should stop before filtering")
        } catch is CancellationError {}
    }
}

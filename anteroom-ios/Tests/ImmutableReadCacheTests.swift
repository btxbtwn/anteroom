import Foundation

/// On-disk immutable cache stays within its byte limit, drops oversized entries,
/// and forgets everything on sign-out including in-flight writes.
@main
struct ImmutableReadCacheTests {
    static func main() async {
        let root = FileManager.default.temporaryDirectory
            .appending(path: "immutable-cache-test-\(UUID().uuidString)", directoryHint: .isDirectory)
        defer { try? FileManager.default.removeItem(at: root) }

        let cache = ImmutableReadCache(directory: root, limit: 16)
        let gen0 = await cache.generation

        // An entry larger than the limit is never stored.
        await cache.store(Data(repeating: 0x41, count: 20), for: "photo/c1/big@v1", generation: gen0)
        let oversized = await cache.data(for: "photo/c1/big@v1")
        precondition(oversized == nil, "Oversized entry must not be stored")

        // Stored entries stay readable across keys and respect the byte limit.
        let first = Data(repeating: 0x42, count: 10)
        let second = Data(repeating: 0x43, count: 10)
        await cache.store(first, for: "photo/c1/p1@v1", generation: gen0)
        let readFirst = await cache.data(for: "photo/c1/p1@v1")
        precondition(readFirst == first, "First entry should be readable")

        try? await Task.sleep(nanoseconds: 10_000_000)
        await cache.store(second, for: "photo/c1/p2@v1", generation: gen0)
        let readSecond = await cache.data(for: "photo/c1/p2@v1")
        precondition(readSecond == second, "Second entry should be readable")
        // Two 10-byte entries exceed the 16-byte limit, so the older entry is evicted.
        let evicted = await cache.data(for: "photo/c1/p1@v1")
        precondition(evicted == nil, "Older entry should be evicted past limit")

        // Sign-out clears disk and rejects any download that started before sign-out.
        await cache.clear()
        let cleared = await cache.data(for: "photo/c1/p2@v1")
        precondition(cleared == nil, "Cleared cache must be empty")
        await cache.store(first, for: "photo/c1/stale@v1", generation: gen0)
        let stale = await cache.data(for: "photo/c1/stale@v1")
        precondition(stale == nil, "Write from before clear must be ignored")

        // A new seller's generation can store again.
        let gen1 = await cache.generation
        await cache.store(first, for: "photo/c1/fresh@v1", generation: gen1)
        let fresh = await cache.data(for: "photo/c1/fresh@v1")
        precondition(fresh == first, "New generation should store normally")

        print("Immutable read cache tests passed")
    }
}

import Foundation

// Standalone macOS builds do not import SwiftUI, where this collection helper lives.
extension Array {
    mutating func move(fromOffsets source: IndexSet, toOffset destination: Int) {
        let moving = source.sorted().map { self[$0] }
        var remaining: [Element] = []
        for (index, element) in enumerated() where !source.contains(index) { remaining.append(element) }
        let adjusted = destination - source.filter { $0 < destination }.count
        remaining.insert(contentsOf: moving, at: Swift.max(0, Swift.min(adjusted, remaining.count)))
        self = remaining
    }
}

@main
struct BulkMeasurementReadingTests {
    static func main() throws {
        let raw = #"{"photos_read":1,"measurements":{"pitToPit":{"status":"check_by_hand","value":12.5,"reads":[12.5,12.625],"reason":"below the usual 14–24 in for a women's M top"},"length":{"status":"accepted","value":27,"reads":[27,27]}}}"#
        let reading = try JSONDecoder().decode(MeasurementReading.self, from: Data(raw.utf8))
        precondition(reading.measurements["pitToPit"]?.status == "check_by_hand")
        precondition(reading.measurements["pitToPit"]?.value == 12.5)
        let reason = "below the usual 14–24 in for a women's M top"
        precondition(reading.measurements["pitToPit"]?.reason == reason)

        var plan = BulkListingPlan()
        let photo = UUID()
        plan.add([photo])
        let item = plan.makeItem(from: [photo])!
        plan.apply(reading, garment: .top, to: item.id)
        precondition(plan.items[0].measurements == ["length": "27"], "check_by_hand must not be filled")
        precondition(plan.items[0].suggested == ["length"])
        precondition(plan.items[0].readNote == "Filled from the photos. Check them. Check by hand: Pit to Pit — read 12.5 in: \(reason). Measure by hand: Sleeve.")

        print("Bulk measurement reading tests passed")
    }
}

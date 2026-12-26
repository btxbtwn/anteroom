import XCTest
@testable import Anteroom

@MainActor
final class BulkEditRegressionTests: XCTestCase {
    func testCostAllowsCentsAndExplainsLimit() throws {
        XCTAssertEqual(try BulkEditView.Field.cost.numericValue("1.25"), .double(1.25))
        XCTAssertThrowsError(try BulkEditView.Field.cost.numericValue("1000000.01")) { error in
            XCTAssertEqual(error.localizedDescription, "Cost must be at most 1,000,000.")
        }
    }

    func testSkippedItemsAreFinished() {
        let summary = BulkRegenerateView.summary(states: ["a": .skipped, "b": .done], total: 2, mode: .rewrite)
        XCTAssertEqual(summary, "1 rewritten · 0 need attention · 1 skipped · 0 remaining")
    }
}

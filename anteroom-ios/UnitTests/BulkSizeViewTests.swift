import SwiftUI
import UIKit
import XCTest
@testable import Anteroom

@MainActor
final class BulkSizeViewTests: XCTestCase {
    func testKeptDraftRecoveryComparisonLayout() async throws {
        var current = ListingEditorModel.Form()
        current.fields.title = "Current linen shirt"
        var kept = current
        kept.fields.title = "Seller's unsaved title"
        kept.price = "19"
        kept.sellerInputs.sku = "Kept SKU"
        let draft = EditorDraft(listingID: "recovery-layout", revisionID: nil, baselineInputs: SellerInputs(),
                                form: kept, pending: [:], savedAt: .now)
        let view = DraftRecoveryView(current: current, draft: draft, recovered: draft.recoveredForm(onto: current),
                                     useKeptCopy: {}, discardKeptCopy: {})
        try await captureLayout(view, name: "Kept edits recovery iPhone")
    }

    /// Render the production item editor on the Simulator with synthetic data only.
    func testReviewAndSuggestedSizeLayouts() async throws {
        for review in [false, true] {
            var plan = BulkListingPlan()
            plan.add([UUID()])
            plan.makeItemEach()
            let id = plan.items[0].id
            plan.applySizeTag(.init(photosRead: 2, status: review ? "conflict" : "accepted",
                                    size: review ? nil : "0", sizes: review ? ["M", "L"] : ["0"]), to: id)
            let editor = BulkItemEditor(plan: .constant(plan), itemID: id, number: 1, thumbnails: [:],
                                        reading: false, readingSize: false, capturedSizeRead: false, readSize: {}, read: {})
            try await captureLayout(NavigationStack { editor },
                                    name: review ? "Size conflict dark iPhone" : "Size zero suggestion light iPhone",
                                    style: review ? .dark : .light)
        }
    }
}

extension XCTestCase {
    @MainActor
    func captureLayout<Content: View>(_ view: Content, name: String, style: UIUserInterfaceStyle? = nil,
                                      delay: Duration = .milliseconds(500)) async throws {
        let host = UIHostingController(rootView: view)
        if let style { host.overrideUserInterfaceStyle = style }
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 393, height: 852))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        if style != nil { host.view.setNeedsLayout() }
        host.view.layoutIfNeeded()
        try await Task.sleep(for: delay)
        let image = UIGraphicsImageRenderer(bounds: host.view.bounds).image { _ in
            host.view.drawHierarchy(in: host.view.bounds, afterScreenUpdates: true)
        }
        let attachment = XCTAttachment(image: image)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}

import XCTest
@testable import Anteroom

@MainActor
final class AssistantCancellationTests: XCTestCase {
    private enum Scenario: Sendable { case cancelled, reconnect, savedChange }

    private func stubListing(_ scenario: Scenario) {
        StubProtocol.answer([{ request in
            switch request.url?.path {
            case "/api/runtime":
                return .init(status: 200, body: #"{"mode":"hosted","features":["generation"],"views":[],"marketplace_forms":[],"action_marketplaces":[]}"#)
            case "/api/status":
                return .init(status: 200, body: #"{"provider_configured":true}"#)
            case "/api/conversations/listing/activity":
                // Idle on open, still working when the seller comes back, done after the resumed stream.
                let calls = StubProtocol.requests.filter { $0.url?.path == request.url?.path }.count
                return .init(status: 200, body: scenario == .reconnect && calls == 2 ? #"{"busy":true,"items":["Writing the title"]}"# : #"{"busy":false,"items":[]}"#)
            case "/api/conversations/listing/generate":
                if scenario == .savedChange { return .init(status: 200, body: "") }
                let resumed = scenario == .reconnect && request.url?.query?.contains("resume=true") == true
                return resumed ? .init(status: 200, body: "data: [DONE]\n\n") : .init(status: 0, body: "", failure: .cancelled)
            case "/api/conversations/listing" where scenario == .savedChange:
                // Saving the change unscheduled the draft on the server.
                return .init(status: 200, body: #"{"id":"listing","status":"draft","created_at":"2026-11-25T10:00:00Z","updated_at":"2026-11-25T10:05:00Z","scheduled_publish_at":null}"#)
            default:
                return .init(status: 200, body: "[]")
            }
        }])
    }

    func testListingStreamCancellationDoesNotReportFailure() async throws {
        stubListing(.cancelled)
        let model = ListingAssistantModel(api: StubSignIn().api(), listingID: "listing")
        await model.load()
        XCTAssertTrue(model.canStart)

        await model.run(.generate)

        XCTAssertNil(model.error)
        XCTAssertEqual(model.runsFailed, 0)
        XCTAssertEqual(model.runsFinished, 0)
        XCTAssertFalse(model.isWorking)
        XCTAssertTrue(model.needsReconnect)
        XCTAssertEqual(model.progress, "Reconnect to check the saved draft.")
        XCTAssertEqual(StubProtocol.requests.filter { $0.url?.path.hasSuffix("/generate") == true }.count, 1)
    }

    /// Back from a lock or a dropped connection, the listing assistant picks
    /// running work back up by itself (resume, never a second submission).
    func testReturningReconnectsToWorkStillRunning() async throws {
        stubListing(.reconnect)
        let model = ListingAssistantModel(api: StubSignIn().api(), listingID: "listing")
        await model.load()
        await model.run(.generate)
        XCTAssertTrue(model.needsReconnect)

        await model.resumeAfterReturn()

        let generates = StubProtocol.requests.filter { $0.url?.path.hasSuffix("/generate") == true }
        XCTAssertEqual(generates.count, 2)
        XCTAssertEqual(generates.last?.url?.query, "resume=true", "Returning observes the work; it never submits it again")
        XCTAssertFalse(model.needsReconnect)
        XCTAssertEqual(model.runsFinished, 1)
    }

    func testReturningWithNothingRunningSendsNothing() async throws {
        stubListing(.cancelled)
        let model = ListingAssistantModel(api: StubSignIn().api(), listingID: "listing")
        await model.load()
        await model.run(.generate)
        XCTAssertTrue(model.needsReconnect)

        await model.resumeAfterReturn()

        XCTAssertEqual(StubProtocol.requests.filter { $0.url?.path.hasSuffix("/generate") == true }.count, 1)
        XCTAssertFalse(model.needsReconnect, "Nothing is running, so the saved draft is current")
        XCTAssertTrue(model.canStart)
    }

    func testListingRunReadsTheScheduleAgainAfterSavingAChange() async throws {
        stubListing(.savedChange)
        let scheduled = Date(timeIntervalSince1970: 1_800_000_000)
        let model = ListingAssistantModel(api: StubSignIn().api(), listingID: "listing", scheduledPublishAt: scheduled)
        await model.load()
        XCTAssertEqual(model.scheduledPublishAt, scheduled)

        await model.run(.generate)

        XCTAssertNil(model.scheduledPublishAt)
    }

    func testStopBeforeThreadCreationDoesNotSend() async {
        StubProtocol.answer(.init(status: 200, body: #"{"id":"a","title":"Question"}"#))
        let model = BusinessAssistantModel(api: StubSignIn().api())
        model.ask("Question")
        await model.stop()
        XCTAssertFalse(model.busy)
        XCTAssertNil(model.threadID)
        XCTAssertEqual(model.answersStopped, 1)
        XCTAssertTrue(StubProtocol.requests.isEmpty)
    }

    func testNewChatBeforeThreadCreationDiscardsQueuedFollowUp() async {
        StubProtocol.answer(.init(status: 200, body: "[]"))
        let model = BusinessAssistantModel(api: StubSignIn().api())
        model.ask("Original question")
        model.ask("Follow-up")
        XCTAssertEqual(model.queued.count, 1)

        await model.open(nil)

        XCTAssertTrue(model.queued.isEmpty)
        model.ask("New question")
        XCTAssertEqual(model.live?.question, "New question")
        await model.stop()
    }

    func testSwitchBeforeSendNeverPostsToNewConversation() async throws {
        StubProtocol.answer(.init(status: 200, body: "[]"))
        let model = BusinessAssistantModel(api: StubSignIn().api())
        model.ask("Original question")
        await model.open("other")
        for _ in 0..<200 where model.busy { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertEqual(model.threadID, "other")
        XCTAssertFalse(StubProtocol.requests.contains { $0.httpMethod == "POST" && $0.url?.path == "/api/assistant/messages" })
    }

    func testFailedTurnReloadDoesNotAnnounceSuccess() async throws {
        StubProtocol.answer([{ request in
            if request.url?.path == "/api/assistant/threads", request.httpMethod == "POST" {
                return .init(status: 200, body: #"{"id":"a","title":"Question"}"#)
            }
            if request.url?.path == "/api/assistant/messages" {
                if request.httpMethod == "GET" { return .init(status: 400, body: #"{"detail":"Unavailable"}"#) }
                return .init(status: 200, body: "data: [DONE]\n\n")
            }
            return .init(status: 200, body: "[]")
        }])
        let model = BusinessAssistantModel(api: StubSignIn().api())
        model.ask("Question")
        for _ in 0..<500 where model.busy { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertFalse(model.busy)
        XCTAssertNotNil(model.error)
        XCTAssertEqual(model.answersFinished, 0)
        XCTAssertEqual(model.answersFailed, 1)
    }

    func testBusinessStreamCancellationDoesNotReconnect() async throws {
        StubProtocol.answer([{ request in
            if request.url?.path == "/api/assistant/messages/resume" {
                // A second attempt succeeds so a regression terminates and reports
                // the unexpected reconnect rather than leaving a retry task running.
                let attempts = StubProtocol.requests.filter { $0.url?.path == request.url?.path }.count
                if attempts == 1 { return .init(status: 0, body: "", failure: .cancelled) }
                return .init(status: 200, body: "")
            }
            return .init(status: 200, body: "[]")
        }])
        let model = BusinessAssistantModel(api: StubSignIn().api())
        await model.open("thread")
        let clock = ContinuousClock()
        let deadline = clock.now.advanced(by: .seconds(5))
        while model.busy, clock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }

        XCTAssertFalse(model.busy)
        XCTAssertNil(model.error)
        XCTAssertEqual(model.answersFailed, 0)
        XCTAssertEqual(StubProtocol.requests.filter { $0.url?.path == "/api/assistant/messages/resume" }.count, 1)
    }
}

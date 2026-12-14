import XCTest
@testable import BridgeCore

final class JobTests: XCTestCase {
    let t0 = Date(timeIntervalSince1970: 1_765_000_000)

    func jobJSON(id: String = "j1", status: String = "working", updated: Double = 1_765_000_010,
                 steps: [JSONValue] = [], module: String = "list-it", result: JSONValue? = nil) -> JSONValue {
        var o: [String: JSONValue] = [
            "id": .string(id), "module": .string(module), "title": "List it", "status": .string(status),
            "started": 1_765_000_000, "updated": .number(updated), "steps": .array(steps),
        ]
        if let result { o["result"] = result }
        return .object(o)
    }

    func testDecodeFullJob() {
        let j = Job.decode(jobJSON(status: "done", steps: [
            ["at": 1_765_000_001, "kind": "heard", "text": "list it"],
            ["at": "2025-12-06T05:46:42Z", "kind": "photo", "text": "Photo 1", "image": "/jobs/j1/photo-1.jpg"],
            ["at": 1_765_000_005_000, "kind": "mystery", "text": "new kind"],
            ["kind": "info", "text": ""],
        ], result: ["text": "Listed at $45"]))!
        XCTAssertEqual(j.id, "j1")
        XCTAssertEqual(j.status, .done)
        XCTAssertEqual(j.steps.count, 3, "an empty step without an image is dropped")
        XCTAssertEqual(j.steps[0].kind, .heard)
        XCTAssertEqual(j.steps[1].image, "/jobs/j1/photo-1.jpg")
        XCTAssertEqual(j.steps[2].kind, .info, "unknown kinds read as info")
        XCTAssertEqual(j.steps[2].at, Date(timeIntervalSince1970: 1_765_000_005), "milliseconds are understood")
        XCTAssertEqual(j.result, "Listed at $45")
        XCTAssertEqual(j.images, ["/jobs/j1/photo-1.jpg"])
    }

    func testDecodeRejectsMissingID() {
        XCTAssertNil(Job.decode(["module": "list-it"]))
        XCTAssertNil(Job.decode("nope"))
    }

    func testUnknownStatusIsWorking() {
        XCTAssertEqual(Job.decode(jobJSON(status: "thinking"))?.status, .working)
        XCTAssertEqual(JobStatus(serverValue: "DONE"), .done)
    }

    func testDefaultTitles() {
        XCTAssertEqual(JobTitles.title(for: "make-a-part"), "Make a part")
        XCTAssertEqual(JobTitles.title(for: "some-new-thing"), "Some New Thing")
        let j = Job.decode(["id": "x", "module": "read-screen"])!
        XCTAssertEqual(j.title, "Read screen")
    }

    func testDateParsing() {
        XCTAssertEqual(DateParsing.date(.string("2025-12-06T05:46:42.500Z"))?.timeIntervalSince1970 ?? 0,
                       1_765_000_002.5, accuracy: 0.01)
        XCTAssertEqual(DateParsing.date(.string("2025-12-06T05:46:42+00:00"))?.timeIntervalSince1970, 1_765_000_002)
        XCTAssertEqual(DateParsing.date(.string("1765000000")), Date(timeIntervalSince1970: 1_765_000_000))
        XCTAssertNil(DateParsing.date(.string("yesterday")))
        XCTAssertNil(DateParsing.date(.bool(true)))
        XCTAssertNil(DateParsing.date(nil))
    }

    func testStatusStages() {
        XCTAssertTrue(JobStatus.done.isFinished)
        XCTAssertTrue(JobStatus.stopped.isFinished)
        XCTAssertFalse(JobStatus.waiting.isFinished)
        XCTAssertLessThan(JobStatus.capturing.stage, JobStatus.working.stage)
    }

    // MARK: Ledger

    func testUpdateSameIDReplacesAndKeepsOrder() {
        var l = JobLedger()
        XCTAssertEqual(l.apply(Job.decode(jobJSON(id: "a", updated: 1_765_000_010))!), .inserted)
        XCTAssertEqual(l.apply(Job.decode(jobJSON(id: "a", status: "done", updated: 1_765_000_020))!), .updated)
        XCTAssertEqual(l.jobs.count, 1)
        XCTAssertEqual(l.jobs[0].status, .done)
    }

    func testStaleUpdateIsIgnored() {
        var l = JobLedger()
        l.apply(Job.decode(jobJSON(id: "a", status: "done", updated: 1_765_000_020))!)
        XCTAssertEqual(l.apply(Job.decode(jobJSON(id: "a", status: "working", updated: 1_765_000_010))!), .ignoredStale)
        XCTAssertEqual(l.jobs[0].status, .done)
    }

    func testHistoryAndLiveMerge() {
        var l = JobLedger()
        let older = Job(id: "old", module: "list-it", title: "List it", status: .done,
                        started: t0.addingTimeInterval(-500), updated: t0.addingTimeInterval(-400))
        let newer = Job(id: "new", module: "list-it", title: "List it", status: .working,
                        started: t0, updated: t0)
        l.apply(newer)
        l.applyHistory([newer, older])
        XCTAssertEqual(l.jobs.map(\.id), ["new", "old"], "newest first, no duplicates")
    }

    func testLimitTrimsOldest() {
        var l = JobLedger(limit: 3)
        for i in 0..<5 {
            l.apply(Job(id: "j\(i)", module: "m", title: "t", status: .done,
                        started: t0.addingTimeInterval(Double(i)), updated: t0.addingTimeInterval(Double(i))))
        }
        XCTAssertEqual(l.jobs.map(\.id), ["j4", "j3", "j2"])
    }

    func testLocalStepsSurviveServerUpdates() {
        var l = JobLedger()
        l.apply(Job(id: "a", module: "list-it", title: "List it", status: .working, started: t0, updated: t0))
        XCTAssertTrue(l.addLocalStep(JobStep(at: t0.addingTimeInterval(5), kind: .error, text: "Glasses not connected."), to: "a"))
        var upd = Job(id: "a", module: "list-it", title: "List it", status: .waiting, started: t0, updated: t0.addingTimeInterval(9))
        upd.steps = [JobStep(at: t0.addingTimeInterval(8), kind: .readback, text: "Title: lamp")]
        l.apply(upd)
        let j = l.job(id: "a")!
        XCTAssertEqual(j.timeline.map(\.text), ["Glasses not connected.", "Title: lamp"])
        XCTAssertEqual(j.localSteps.first?.origin, .phone)
    }

    func testLocalStepAlreadyListedByServerIsDropped() {
        var l = JobLedger()
        var j = Job(id: "a", module: "list-it", title: "List it", status: .working, started: t0, updated: t0)
        j.steps = [JobStep(at: t0.addingTimeInterval(1), kind: .readback, text: "Working on the listing.")]
        l.apply(j)
        XCTAssertFalse(l.addLocalStep(JobStep(at: t0.addingTimeInterval(2), kind: .said, text: "working on the listing"), to: "a"))
        // And the other way round: a phone line the server later lists goes away.
        XCTAssertTrue(l.addLocalStep(JobStep(at: t0.addingTimeInterval(3), kind: .said, text: "Three."), to: "a"))
        var upd = j
        upd.updated = t0.addingTimeInterval(4)
        upd.steps.append(JobStep(at: t0.addingTimeInterval(3.5), kind: .info, text: "three"))
        l.apply(upd)
        XCTAssertEqual(l.job(id: "a")!.localSteps.count, 0)
        XCTAssertEqual(l.job(id: "a")!.timeline.count, 2)
    }

    func testServerJobAdoptsPhoneJob() {
        var l = JobLedger()
        let localID = l.startLocal(module: "read-screen", status: .capturing, now: t0,
                                   firstStep: JobStep(at: t0, kind: .info, text: "Hold still."))
        XCTAssertTrue(localID.hasPrefix("local-"))
        let server = Job(id: "srv1", module: "read-screen", title: "Read screen", status: .working,
                         started: t0.addingTimeInterval(1), updated: t0.addingTimeInterval(2))
        l.apply(server)
        XCTAssertNil(l.job(id: localID))
        XCTAssertEqual(l.jobs.count, 1)
        XCTAssertEqual(l.job(id: "srv1")?.localSteps.map(\.text), ["Hold still."])
    }

    func testOldPhoneJobIsNotAdopted() {
        var l = JobLedger()
        let localID = l.startLocal(module: "read-screen", status: .done, now: t0)
        l.apply(Job(id: "srv", module: "read-screen", title: "Read screen", status: .working,
                    started: t0.addingTimeInterval(600), updated: t0.addingTimeInterval(600)))
        XCTAssertNotNil(l.job(id: localID))
        XCTAssertEqual(l.jobs.count, 2)
    }

    func testCurrentPrefersActiveThenLingers() {
        var l = JobLedger()
        l.apply(Job(id: "done", module: "m", title: "t", status: .done, started: t0, updated: t0.addingTimeInterval(30)))
        XCTAssertEqual(l.current(now: t0.addingTimeInterval(60))?.id, "done")
        XCTAssertNil(l.current(now: t0.addingTimeInterval(30 + JobLedger.lingerAfterFinish + 1)))
        l.apply(Job(id: "active", module: "m", title: "t", status: .capturing,
                    started: t0.addingTimeInterval(-100), updated: t0.addingTimeInterval(1)))
        XCTAssertEqual(l.current(now: t0.addingTimeInterval(60))?.id, "active")
        XCTAssertEqual(l.activeJobID(), "active")
    }

    func testUpdateLocalAndAbandoned() {
        var l = JobLedger()
        let id = l.startLocal(module: "read-screen", status: .capturing, now: t0)
        l.updateLocal(id: id, status: .working, step: JobStep(at: t0.addingTimeInterval(2), kind: .working, text: "Reading"),
                      now: t0.addingTimeInterval(2))
        XCTAssertEqual(l.job(id: id)?.status, .working)
        XCTAssertEqual(l.job(id: id)?.timeline.count, 1)
        l.closeAbandonedLocalJobs(now: t0.addingTimeInterval(10))
        XCTAssertEqual(l.job(id: id)?.status, .working, "not old enough yet")
        l.closeAbandonedLocalJobs(now: t0.addingTimeInterval(1000))
        XCTAssertEqual(l.job(id: id)?.status, .stopped)
    }

    func testLedgerPersistsThroughCodable() throws {
        var l = JobLedger()
        l.apply(Job.decode(jobJSON(steps: [["at": 1_765_000_001, "kind": "heard", "text": "hi"]]))!)
        l.addLocalStep(JobStep(at: t0.addingTimeInterval(3), kind: .error, text: "Oops"), to: "j1")
        let data = try JSONEncoder().encode(l)
        let back = try JSONDecoder().decode(JobLedger.self, from: data)
        XCTAssertEqual(back, l)
    }

    func testActivityLogFoldsRepeatsAndCaps() {
        var a = ActivityLog(limit: 3)
        a.add(ActivityItem(at: t0, kind: .heard, text: "photo"))
        a.add(ActivityItem(at: t0.addingTimeInterval(1), kind: .heard, text: "photo"))
        XCTAssertEqual(a.items.count, 1)
        a.add(ActivityItem(at: t0.addingTimeInterval(5), kind: .heard, text: "photo"))
        a.add(ActivityItem(at: t0.addingTimeInterval(6), kind: .said, text: "2"))
        a.add(ActivityItem(at: t0.addingTimeInterval(7), kind: .said, text: "3"))
        XCTAssertEqual(a.items.count, 3)
        XCTAssertEqual(a.items.map(\.text), ["photo", "2", "3"])
        XCTAssertEqual(a.recent(2).map(\.text), ["2", "3"])
    }
}

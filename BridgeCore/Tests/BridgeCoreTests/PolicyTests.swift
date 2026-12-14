import XCTest
@testable import BridgeCore

final class PolicyTests: XCTestCase {
    let t0 = Date(timeIntervalSince1970: 1_765_000_000)

    func testDedupeWithinWindow() {
        var d = SpeechDeduper(window: 60)
        XCTAssertTrue(d.shouldSpeak("Can't reach EVO-X1.", now: t0))
        XCTAssertFalse(d.shouldSpeak("can't reach  evo-x1", now: t0.addingTimeInterval(30)))
        XCTAssertTrue(d.shouldSpeak("Glasses not connected.", now: t0.addingTimeInterval(31)))
        XCTAssertTrue(d.shouldSpeak("Can't reach EVO-X1.", now: t0.addingTimeInterval(61)))
    }

    func testUserActionClearsDedupe() {
        var d = SpeechDeduper()
        XCTAssertTrue(d.shouldSpeak("Title: lamp. Price 45.", now: t0))
        d.noteUserAction()
        XCTAssertTrue(d.shouldSpeak("Title: lamp. Price 45.", now: t0.addingTimeInterval(5)))
    }

    func testEmptyTextIsNeverSpoken() {
        var d = SpeechDeduper()
        XCTAssertFalse(d.shouldSpeak("   ", now: t0))
        XCTAssertFalse(d.shouldSpeak("...", now: t0))
    }

    func testKeepAlive() {
        let k = SpeechKeepAlive()
        XCTAssertEqual(k.decide(startedAt: t0, lastWordsAt: nil, now: t0.addingTimeInterval(10)), .keep)
        XCTAssertEqual(k.decide(startedAt: t0, lastWordsAt: nil, now: t0.addingTimeInterval(46)), .restart)
        XCTAssertEqual(k.decide(startedAt: t0, lastWordsAt: t0.addingTimeInterval(45.5), now: t0.addingTimeInterval(46)), .keep,
                       "don't cut a sentence")
        XCTAssertEqual(k.decide(startedAt: t0, lastWordsAt: t0.addingTimeInterval(44), now: t0.addingTimeInterval(46)), .restart)
        XCTAssertEqual(k.decide(startedAt: t0, lastWordsAt: t0.addingTimeInterval(54.9), now: t0.addingTimeInterval(55)), .restart,
                       "the hard limit wins")
    }

    func testNotifyPolicy() {
        XCTAssertFalse(NotifyPolicy.worthNotifying("3", isProblem: false))
        XCTAssertFalse(NotifyPolicy.worthNotifying("12.", isProblem: false))
        XCTAssertFalse(NotifyPolicy.worthNotifying("Ok", isProblem: false))
        XCTAssertTrue(NotifyPolicy.worthNotifying("Ready. Say list it.", isProblem: false))
        XCTAssertTrue(NotifyPolicy.worthNotifying("x", isProblem: true))
    }

    func testDeepLinks() {
        func p(_ s: String) -> AppCommand? { AppCommand.parse(URL(string: s)!) }
        XCTAssertEqual(p("glassesbridge://wake"), .wake)
        XCTAssertEqual(p("glassesbridge://read-screen"), .readScreen)
        XCTAssertEqual(p("glassesbridge://stop"), .stop)
        XCTAssertEqual(p("glassesbridge://module/list-it"), .module("list-it"))
        XCTAssertEqual(p("glassesbridge://module"), .wake)
        XCTAssertEqual(p("glassesbridge://module/bad%20id"), .wake)
        XCTAssertEqual(p("glassesbridge://cmd/done"), .verb("done"))
        XCTAssertEqual(p("glassesbridge://cmd/wake"), .wake)
        XCTAssertNil(p("glassesbridge://cmd/rm-rf"))
        XCTAssertNil(p("glassesbridge://cmd"))
        XCTAssertNil(p("glassesbridge://?metaWearablesAction=register"), "Meta AI's return link goes to the toolkit")
        XCTAssertNil(p("https://wake"))
    }

    func testCommandPayloads() {
        XCTAssertEqual(AppCommand.wake.controlPayload, ["name": "wake"])
        XCTAssertEqual(AppCommand.module("list-it").controlPayload, ["name": "module", "arg": "list-it"])
        XCTAssertEqual(AppCommand.stop.controlPayload, ["name": "cancel"])
        XCTAssertNil(AppCommand.readScreen.controlPayload)
        XCTAssertEqual(AppCommand.module("make-a-part").label, "Make a part")
    }
}

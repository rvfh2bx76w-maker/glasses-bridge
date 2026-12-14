import XCTest
@testable import BridgeCore

final class SigningTests: XCTestCase {
    func profile(_ date: String) -> Data {
        // A signed blob around the plist, like the real file.
        var d = Data([0x30, 0x82, 0x01, 0x00, 0x06, 0x09])
        d.append(Data("""
        <?xml version="1.0" encoding="UTF-8"?>
        <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
        <plist version="1.0"><dict>
        <key>AppIDName</key><string>Glasses Bridge</string>
        <key>ExpirationDate</key><date>\(date)</date>
        </dict></plist>
        """.utf8))
        d.append(Data([0xA0, 0x82, 0x00, 0x10]))
        return d
    }

    func testReadsTheExpiryFromAProfile() {
        let d = Signing.expiry(profile: profile("2026-12-21T06:00:00Z"))
        XCTAssertEqual(d, ISO8601DateFormatter().date(from: "2026-12-21T06:00:00Z"))
    }

    func testNoPlistMeansNoDate() {
        XCTAssertNil(Signing.expiry(profile: Data("not a profile".utf8)))
    }

    func testReminderIsADayBeforeAndNeverInThePast() {
        let end = Date(timeIntervalSince1970: 1_000_000)
        XCTAssertEqual(Signing.reminderDate(expires: end, now: end.addingTimeInterval(-3 * 86_400)),
                       end.addingTimeInterval(-86_400))
        XCTAssertNil(Signing.reminderDate(expires: end, now: end.addingTimeInterval(-3_600)))
    }

    func row(_ f: SetupFacts) -> ChecklistRow { Checklist.rows(f).first { $0.id == .signing }! }

    func testSigningRowByDaysLeft() {
        let now = Date(timeIntervalSince1970: 2_000_000)
        var f = SetupFacts(now: now)
        XCTAssertEqual(row(f).status, .ok)  // no profile: nothing to warn about
        f.signingExpires = now.addingTimeInterval(5 * 86_400)
        XCTAssertEqual(row(f).status, .ok)
        f.signingExpires = now.addingTimeInterval(30 * 3_600)
        XCTAssertEqual(row(f).status, .warning)
        XCTAssertNotNil(row(f).fix)
        XCTAssertTrue(row(f).detail.contains("tomorrow"))
        f.signingExpires = now.addingTimeInterval(3_600)
        XCTAssertTrue(row(f).detail.contains("today"))
        f.signingExpires = now.addingTimeInterval(-60)
        XCTAssertEqual(row(f).status, .problem)
    }

    func testSigningNeverBlocksReady() {
        let now = Date(timeIntervalSince1970: 2_000_000)
        var a = SetupFacts(now: now)
        var b = a
        b.signingExpires = now.addingTimeInterval(3_600)
        a.signingExpires = nil
        XCTAssertEqual(Checklist.isReady(a), Checklist.isReady(b))
    }
}

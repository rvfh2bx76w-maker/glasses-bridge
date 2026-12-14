import XCTest
@testable import BridgeCore

final class ChecklistTests: XCTestCase {
    func allGood() -> SetupFacts {
        SetupFacts(registration: .registered,
                   glasses: GlassesFacts(seen: 1, connected: true, name: "Ray-Ban Meta", batteryPercent: 80, worn: true),
                   camera: .granted, glassesMic: .granted, phoneSpeech: .granted, notifications: .granted,
                   server: .reachable(HealthReport(ok: true, allowed: true, version: "0.4.0")),
                   control: .connected, media: .connected)
    }

    func row(_ f: SetupFacts, _ id: RowID) -> ChecklistRow { Checklist.rows(f).first { $0.id == id }! }

    func testAllRowsPresentInOrder() {
        XCTAssertEqual(Checklist.rows(SetupFacts()).map(\.id), RowID.allCases)
    }

    func testAllGoodIsReady() {
        let f = allGood()
        XCTAssertTrue(Checklist.isReady(f))
        XCTAssertTrue(Checklist.rows(f).allSatisfy { $0.status == .ok }, "\(Checklist.rows(f))")
        XCTAssertEqual(Checklist.summary(f), "All set. Double-tap the glasses to start.")
        XCTAssertTrue(row(f, .glasses).detail.contains("battery 80%"))
    }

    func testNotRegisteredBlocksGlasses() {
        var f = allGood()
        f.registration = .notRegistered
        XCTAssertEqual(row(f, .metaAI).status, .problem)
        XCTAssertEqual(row(f, .metaAI).action, .registerWithMetaAI)
        XCTAssertEqual(row(f, .glasses).status, .waiting)
        XCTAssertFalse(Checklist.isReady(f))
    }

    func testFirmwareUpdate() {
        var f = allGood()
        f.glasses.firmwareUpdateNeeded = true
        XCTAssertEqual(row(f, .glasses).status, .problem)
        XCTAssertEqual(row(f, .glasses).action, .openFirmwareUpdate)
    }

    func testGlassesPairedButNotConnected() {
        var f = allGood()
        f.glasses = GlassesFacts(seen: 1, connected: false)
        let r = row(f, .glasses)
        XCTAssertEqual(r.status, .problem)
        XCTAssertTrue(r.detail.contains("not connected"))
        XCTAssertNotNil(r.fix)
    }

    func testServerUnreachableExplainsAndBlocksLinks() {
        var f = allGood()
        f.server = .unreachable("The request timed out.")
        f.control = .retrying(attempt: 3, delay: 4, reason: "timed out")
        f.media = .retrying(attempt: 3, delay: 4, reason: "timed out")
        XCTAssertEqual(row(f, .server).status, .problem)
        XCTAssertTrue(row(f, .server).fix!.contains("Tailscale"))
        XCTAssertEqual(row(f, .tailscale).status, .waiting)
        XCTAssertEqual(row(f, .control).status, .waiting)
        XCTAssertFalse(Checklist.isReady(f))
        XCTAssertEqual(Checklist.summary(f), "1 thing needs fixing.")
    }

    func testNotAllowed() {
        var f = allGood()
        f.server = .reachable(HealthReport(ok: true, allowed: false))
        f.control = .retrying(attempt: 1, delay: 1, reason: "403")
        XCTAssertEqual(row(f, .tailscale).status, .problem)
        XCTAssertEqual(row(f, .control).status, .waiting)
        XCTAssertFalse(Checklist.isReady(f))
    }

    func testLinkRetrying() {
        var f = allGood()
        f.control = .retrying(attempt: 2, delay: 1.5, reason: "closed")
        let r = row(f, .control)
        XCTAssertEqual(r.status, .problem)
        XCTAssertEqual(r.action, .reconnect)
        XCTAssertTrue(r.detail.contains("2 s"))
        XCTAssertFalse(Checklist.isReady(f))
    }

    func testMediaDownStillReadyForHandsFree() {
        var f = allGood()
        f.media = .off
        XCTAssertTrue(Checklist.isReady(f))
        XCTAssertEqual(row(f, .media).status, .problem)
        XCTAssertEqual(Checklist.summary(f), "Ready, with 1 thing to fix.")
    }

    func testPermissions() {
        var f = allGood()
        f.camera = .notAsked
        f.notifications = .denied
        f.phoneSpeech = .denied
        XCTAssertEqual(row(f, .camera).status, .problem)
        XCTAssertEqual(row(f, .camera).action, .requestCamera)
        XCTAssertEqual(row(f, .notifications).status, .warning, "notifications are optional")
        XCTAssertEqual(row(f, .notifications).action, .openSettings)
        XCTAssertEqual(row(f, .phoneSpeech).status, .warning, "the phone recognizer is only a backup when the glasses mic works")
        f.glassesMic = .denied
        XCTAssertEqual(row(f, .phoneSpeech).status, .problem)
        f.camera = .cannotCheck("Connect the glasses first.")
        XCTAssertEqual(row(f, .camera).status, .waiting)
        let attention = Checklist.attention(Checklist.rows(f)).map(\.id)
        XCTAssertEqual(attention.first, .glassesMic)
        XCTAssertTrue(attention.contains(.notifications))
    }

    func testServerWarnings() {
        var f = allGood()
        f.server = .reachable(HealthReport(ok: true, allowed: true, ffmpeg: false, diskFreeGB: 2))
        XCTAssertEqual(row(f, .server).status, .warning)
        XCTAssertTrue(row(f, .server).detail.contains("ffmpeg"))
        XCTAssertTrue(Checklist.isReady(f), "a server warning doesn't stop hands-free")
    }

    func testHealthParsing() {
        let allowed = #"{"ok":true,"allowed":true,"service":"glasses-bridge","version":"0.4.0","uptime_s":12.5,"phone":{"media":true,"control":false},"video":{"streaming":false,"last_frame_age_s":null},"modules":{"list-it":true,"make-a-part":false},"checks":{"ffmpeg":true,"disk_free_gb":120.4}}"#
        let r = HealthReport.parse(Data(allowed.utf8))!
        XCTAssertTrue(r.allowed)
        XCTAssertEqual(r.version, "0.4.0")
        XCTAssertEqual(r.phoneMedia, true)
        XCTAssertEqual(r.phoneControl, false)
        XCTAssertNil(r.lastFrameAgeSeconds)
        XCTAssertEqual(r.modules["make-a-part"], false)
        XCTAssertEqual(r.diskFreeGB, 120.4)
        XCTAssertTrue(r.serverWarnings.isEmpty)

        let anon = HealthReport.parse(Data(#"{"ok":true,"service":"glasses-bridge","version":"0.4.0","allowed":false}"#.utf8))!
        XCTAssertFalse(anon.allowed)
        XCTAssertNil(HealthReport.parse(Data("<html>".utf8)))
        XCTAssertNil(HealthReport.parse(Data(#"{"hello":1}"#.utf8)))
    }
}

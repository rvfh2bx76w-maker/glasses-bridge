import XCTest
@testable import BridgeCore

final class EnvelopeTests: XCTestCase {
    func testRoundTrip() {
        let env = Envelope(type: "cmd", payload: ["name": "module", "arg": "list-it", "n": 3, "on": true],
                           id: "abc", ts: 1_765_000_000_123)
        let text = env.encoded()
        XCTAssertTrue(text.contains("\"ts\":1765000000123"), text)
        XCTAssertTrue(text.contains("\"n\":3"), text)
        XCTAssertFalse(text.contains("3.0"), text)
        let back = Envelope.decode(text)
        XCTAssertEqual(back, env)
    }

    func testDecodeIsLenient() {
        let e = Envelope.decode(#"{"type":"say","payload":{"text":"Hi","interrupt":false}}"#)
        XCTAssertEqual(e?.type, "say")
        XCTAssertEqual(e?.v, 1)
        XCTAssertEqual(e?.payload.string("text"), "Hi")
        XCTAssertEqual(e?.payload.bool("interrupt"), false)
    }

    func testRejectsNonMessages() {
        XCTAssertNil(Envelope.decode("not json"))
        XCTAssertNil(Envelope.decode(#"{"payload":{}}"#))
        XCTAssertNil(Envelope.decode(#"[1,2]"#))
        XCTAssertNil(Envelope.decode(#"{"type":""}"#))
    }

    func testBoolAndNumberStayDistinct() {
        let e = Envelope.decode(#"{"type":"x","payload":{"a":true,"b":1,"c":1.5,"d":null,"e":[1,"two"]}}"#)!
        XCTAssertEqual(e.payload["a"], .bool(true))
        XCTAssertEqual(e.payload["b"], .number(1))
        XCTAssertEqual(e.payload.int("b"), 1)
        XCTAssertNil(e.payload.int("c"))
        XCTAssertEqual(e.payload.double("c"), 1.5)
        XCTAssertEqual(e.payload["d"], .null)
        XCTAssertEqual(e.payload.array("e"), [.number(1), .string("two")])
        XCTAssertNil(e.payload.bool("b"))
    }

    func testUnicodeAndSlashes() {
        let env = Envelope(type: "speech", payload: ["text": "café / naïve \"quoted\""], id: "1", ts: 1)
        XCTAssertEqual(Envelope.decode(env.encoded())?.payload.string("text"), "café / naïve \"quoted\"")
    }

    func testWelcome() {
        let e = Envelope.decode(#"{"type":"welcome","payload":{"server_version":"0.4.0","modules":[{"id":"list-it","title":"List it"},{"id":"make-a-part"},{"title":"no id"}],"features":["jobs","say"]}}"#)!
        let w = ServerWelcome(payload: e.payload)
        XCTAssertEqual(w.serverVersion, "0.4.0")
        XCTAssertEqual(w.modules.map(\.id), ["list-it", "make-a-part"])
        XCTAssertEqual(w.modules[1].title, "make-a-part")
        XCTAssertTrue(w.has("jobs"))
        XCTAssertFalse(w.has("video"))
    }

    func testConductorState() {
        let s = ConductorState(payload: ["phase": "capture", "module": "list-it", "module_title": "List it",
                                         "photos": 2, "min_photos": 3, "max_photos": 8,
                                         "options": ["a", "b"], "parked": false])
        XCTAssertEqual(s.jobStatus, .capturing)
        XCTAssertEqual(s.photos, 2)
        XCTAssertEqual(s.options, ["a", "b"])
        XCTAssertEqual(ConductorState(payload: ["phase": "confirm_go"]).jobStatus, .waiting)
        XCTAssertTrue(ConductorState(payload: [:]).isIdle)
    }

    func testScreenResult() {
        let ok = ScreenResult(payload: ["state": "done", "text": "Hello", "spoken": true])
        XCTAssertTrue(ok.ok)
        XCTAssertTrue(ok.spoken)
        XCTAssertEqual(ok.spokenLine, "Hello")
        let empty = ScreenResult(payload: ["state": "done", "text": "  "])
        XCTAssertFalse(empty.spoken)
        XCTAssertEqual(empty.spokenLine, "I didn't find any text on that screen.")
        let bad = ScreenResult(payload: ["state": "failed", "error": "no frames"])
        XCTAssertFalse(bad.ok)
        XCTAssertTrue(bad.spokenLine.contains("no frames"))
    }
}

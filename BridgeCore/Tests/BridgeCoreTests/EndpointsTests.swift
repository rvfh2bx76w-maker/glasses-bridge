import XCTest
@testable import BridgeCore

final class EndpointsTests: XCTestCase {
    func testDefaultDerivesEverything() {
        let e = ServerEndpoints.default
        XCTAssertEqual(e.host, "evo-x1.taild0def2.ts.net:8796")
        XCTAssertEqual(e.media.absoluteString, "wss://evo-x1.taild0def2.ts.net:8796/glasses")
        XCTAssertEqual(e.control.absoluteString, "wss://evo-x1.taild0def2.ts.net:8796/control")
        XCTAssertEqual(e.live.absoluteString, "wss://evo-x1.taild0def2.ts.net:8796/live")
        XCTAssertEqual(e.health.absoluteString, "https://evo-x1.taild0def2.ts.net:8796/health")
        XCTAssertEqual(e.jobs(limit: 50).absoluteString, "https://evo-x1.taild0def2.ts.net:8796/jobs.json?limit=50")
    }

    func testListItPanel() {
        XCTAssertEqual(ServerEndpoints.default.listIt.absoluteString, "https://evo-x1.taild0def2.ts.net:8795/")
        XCTAssertEqual(ServerEndpoints(host: "evo-x1:8796")!.listIt.absoluteString, "https://evo-x1:8795/")
        XCTAssertEqual(ServerEndpoints(host: "evo-x1.ts.net")!.listIt.absoluteString, "https://evo-x1.ts.net:8795/")
    }

    func testNormalize() {
        XCTAssertEqual(ServerEndpoints.normalize("  wss://Evo-X1.ts.net:8796/glasses "), "evo-x1.ts.net:8796")
        XCTAssertEqual(ServerEndpoints.normalize("https://evo-x1.ts.net/health?x=1"), "evo-x1.ts.net")
        XCTAssertEqual(ServerEndpoints.normalize("evo-x1:8796"), "evo-x1:8796")
        XCTAssertEqual(ServerEndpoints.normalize("100.64.0.1:8796"), "100.64.0.1:8796")
        XCTAssertNil(ServerEndpoints.normalize(""))
        XCTAssertNil(ServerEndpoints.normalize("   "))
        XCTAssertNil(ServerEndpoints.normalize("user@evo"))
        XCTAssertNil(ServerEndpoints.normalize("evo x1"))
        XCTAssertNil(ServerEndpoints.normalize("evo:99999"))
        XCTAssertNil(ServerEndpoints.normalize("evo:"))
        XCTAssertNil(ServerEndpoints.normalize("wss://"))
        XCTAssertNil(ServerEndpoints.normalize("évo"))
    }

    func testMigration() {
        XCTAssertEqual(ServerEndpoints.migrate(serverURL: "wss://evo-x1.tn.ts.net:8796/glasses",
                                               controlURL: "wss://evo-x1.tn.ts.net:8797/control"),
                       "evo-x1.tn.ts.net:8796")
        XCTAssertEqual(ServerEndpoints.migrate(serverURL: "", controlURL: "wss://evo-x1.tn.ts.net:8797/control"),
                       "evo-x1.tn.ts.net:8796")
        XCTAssertEqual(ServerEndpoints.migrate(serverURL: nil, controlURL: "wss://other:9000/control"), "other:9000")
        XCTAssertNil(ServerEndpoints.migrate(serverURL: nil, controlURL: nil))
        XCTAssertNil(ServerEndpoints.migrate(serverURL: "", controlURL: ""))
    }

    func testResourceStaysOnHost() {
        let e = ServerEndpoints(host: "evo:8796")!
        XCTAssertEqual(e.resource("/jobs/a/photo-1.jpg")?.absoluteString, "https://evo:8796/jobs/a/photo-1.jpg")
        XCTAssertEqual(e.resource("jobs/a/photo-1.jpg")?.absoluteString, "https://evo:8796/jobs/a/photo-1.jpg")
        XCTAssertEqual(e.resource("https://evo:8796/jobs/a/p.jpg")?.absoluteString, "https://evo:8796/jobs/a/p.jpg")
        XCTAssertNil(e.resource("https://elsewhere.com/p.jpg"))
        XCTAssertNil(e.resource("http://evo:8796/p.jpg"))
        XCTAssertNil(e.resource("/jobs/../../etc"))
        XCTAssertNil(e.resource(""))
    }

    func testLiveCommand() {
        XCTAssertEqual(AppCommand.parse(URL(string: "glassesbridge://live")!), .live)
        XCTAssertNil(AppCommand.live.controlPayload)
        XCTAssertEqual(AppCommand.live.label, "Gemini Live")
    }
}

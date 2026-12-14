import XCTest
@testable import BridgeCore

final class BackoffTests: XCTestCase {
    func testScheduleWithoutJitter() {
        var b = Backoff(jitter: 0)
        let delays = (0..<9).map { _ in b.next() }
        XCTAssertEqual(delays, [1, 2, 4, 8, 15, 30, 30, 30, 30])
        XCTAssertEqual(b.attempt, 9)
    }

    func testResetStartsOver() {
        var b = Backoff(jitter: 0)
        _ = b.next(); _ = b.next(); _ = b.next()
        b.reset()
        XCTAssertEqual(b.attempt, 0)
        XCTAssertEqual(b.next(), 1)
    }

    func testJitterStaysInBoundsAndUnderCap() {
        var low = Backoff(jitter: 0.2)
        var high = Backoff(jitter: 0.2)
        for i in 0..<10 {
            let base = Backoff.baseDelay(forAttempt: i)
            let l = low.next(random: { $0.lowerBound })
            let h = high.next(random: { $0.upperBound })
            XCTAssertEqual(l, max(Backoff.floor, base * 0.8), accuracy: 0.0001)
            XCTAssertEqual(h, min(Backoff.cap, base * 1.2), accuracy: 0.0001)
            XCTAssertLessThanOrEqual(h, 30)
        }
    }

    func testRandomJitterIsBounded() {
        var b = Backoff()
        for _ in 0..<200 {
            let d = b.next()
            XCTAssertGreaterThanOrEqual(d, Backoff.floor)
            XCTAssertLessThanOrEqual(d, Backoff.cap)
        }
    }

    func testLinkStatusWords() {
        XCTAssertEqual(LinkStatus.retrying(attempt: 2, delay: 3.2, reason: "").words, "Retrying in 4 s")
        XCTAssertEqual(LinkStatus.connected.words, "Connected")
        XCTAssertTrue(LinkStatus.connected.isConnected)
        XCTAssertFalse(LinkStatus.connecting.isConnected)
    }
}

import Foundation

/// Reconnect timing: 1, 2, 4, 8, 15, then 30 seconds for every later try, each
/// with a little jitter so the two links never retry in lockstep. Reset after a
/// successful connect.
public struct Backoff: Sendable, Equatable {
    public static let schedule: [Double] = [1, 2, 4, 8, 15, 30]
    public static let cap: Double = 30
    public static let floor: Double = 0.5

    public private(set) var attempt = 0
    /// Plus or minus this fraction of the base delay.
    public var jitter: Double

    public init(jitter: Double = 0.2) {
        self.jitter = max(0, min(jitter, 0.5))
    }

    public static func baseDelay(forAttempt n: Int) -> Double {
        schedule[min(max(n, 0), schedule.count - 1)]
    }

    /// The wait before the next try. `random` returns a value in the range it is
    /// given; tests pass a fixed one.
    public mutating func next(random: (ClosedRange<Double>) -> Double = { Double.random(in: $0) }) -> Double {
        let base = Backoff.baseDelay(forAttempt: attempt)
        attempt += 1
        let factor = jitter > 0 ? random(-jitter...jitter) : 0
        return min(Backoff.cap, max(Backoff.floor, base * (1 + factor)))
    }

    public mutating func reset() { attempt = 0 }
}

/// What a link is doing, in words a person reads.
public enum LinkStatus: Equatable, Sendable {
    case off
    case connecting
    case connected
    /// Waiting `delay` seconds before try number `attempt`.
    case retrying(attempt: Int, delay: Double, reason: String)

    public var isConnected: Bool { self == .connected }

    public var words: String {
        switch self {
        case .off: return "Off"
        case .connecting: return "Connecting"
        case .connected: return "Connected"
        case .retrying(_, let delay, _): return "Retrying in \(Int(delay.rounded(.up))) s"
        }
    }
}

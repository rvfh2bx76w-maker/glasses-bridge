import Foundation

/// Decides whether a spoken line is said again. The same text isn't repeated
/// within the window (60 s), so a reconnect loop can't nag. Anything the person
/// does (a tap, a word, a button) clears the memory: if they ask "repeat", or
/// tap Wake again while EVO-X1 is still down, they hear it again.
public struct SpeechDeduper: Sendable, Equatable {
    public var window: TimeInterval
    private var lastSpoken: [String: Date] = [:]

    public init(window: TimeInterval = 60) { self.window = window }

    public mutating func shouldSpeak(_ text: String, now: Date = Date()) -> Bool {
        let key = SpeechDeduper.key(text)
        guard !key.isEmpty else { return false }
        prune(now: now)
        if let last = lastSpoken[key], now.timeIntervalSince(last) < window { return false }
        lastSpoken[key] = now
        return true
    }

    public mutating func noteUserAction() { lastSpoken.removeAll() }

    public static func key(_ text: String) -> String {
        text.lowercased()
            .split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
            .trimmingCharacters(in: CharacterSet.punctuationCharacters.union(.whitespaces))
    }

    private mutating func prune(now: Date) {
        lastSpoken = lastSpoken.filter { now.timeIntervalSince($0.value) < window }
    }
}

/// Speech recognition (on the glasses, and Apple's on the phone) stops by
/// itself after about a minute. While listening, restart it before that, at a
/// quiet moment so a sentence isn't cut in half.
public struct SpeechKeepAlive: Sendable, Equatable {
    /// Restart once this old, if it's quiet.
    public var softLimit: TimeInterval = 45
    /// Restart at this age no matter what.
    public var hardLimit: TimeInterval = 55
    /// "Quiet" means no words for this long.
    public var quietGap: TimeInterval = 1.2

    public init() {}

    public enum Decision: Equatable, Sendable { case keep, restart }

    public func decide(startedAt: Date, lastWordsAt: Date?, now: Date) -> Decision {
        let age = now.timeIntervalSince(startedAt)
        if age >= hardLimit { return .restart }
        guard age >= softLimit else { return .keep }
        guard let w = lastWordsAt else { return .restart }
        return now.timeIntervalSince(w) >= quietGap ? .restart : .keep
    }
}

/// What a notification shows when the app is in the background. Bare photo
/// counts ("3") and other tiny lines aren't worth a buzz.
public enum NotifyPolicy {
    public static func worthNotifying(_ text: String, isProblem: Bool) -> Bool {
        if isProblem { return true }
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.count < 4 { return false }
        if Double(t.trimmingCharacters(in: .punctuationCharacters)) != nil { return false }
        return true
    }
}

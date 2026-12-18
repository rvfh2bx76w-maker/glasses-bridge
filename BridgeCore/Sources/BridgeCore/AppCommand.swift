import Foundation

/// Everything the person can ask for from outside the app: Siri, Shortcuts,
/// the Action button, a glassesbridge:// link, or the big buttons.
public enum AppCommand: Equatable, Sendable {
    case wake
    case readScreen
    case live
    case module(String)
    case stop
    /// Any other conductor verb: done, cancel, repeat, status, photo, go, yes, no, later, help.
    case verb(String)

    public static let knownVerbs: Set<String> = [
        "wake", "photo", "done", "cancel", "undo", "go", "yes", "no", "stop", "repeat", "status", "help", "later",
    ]

    /// glassesbridge://wake, glassesbridge://read-screen, glassesbridge://live, glassesbridge://stop,
    /// glassesbridge://module/list-it, glassesbridge://cmd/done.
    /// Nil for anything else (Meta AI's return link goes to the toolkit).
    public static func parse(_ url: URL) -> AppCommand? {
        guard url.scheme?.lowercased() == "glassesbridge" else { return nil }
        let host = (url.host ?? "").lowercased()
        let parts = url.path.split(separator: "/").map { String($0).lowercased() }
        switch host {
        case "wake": return .wake
        case "read-screen", "readscreen", "read": return .readScreen
        case "live": return .live
        case "stop": return .stop
        case "module":
            guard let m = parts.first, isSafeID(m) else { return .wake }
            return .module(m)
        case "cmd":
            guard let c = parts.first, knownVerbs.contains(c) else { return nil }
            if c == "wake" { return .wake }
            return .verb(c)
        default:
            return nil
        }
    }

    static func isSafeID(_ s: String) -> Bool {
        !s.isEmpty && s.count <= 40 && s.allSatisfy { $0.isLetter || $0.isNumber || $0 == "-" || $0 == "_" }
    }

    /// The `cmd` message for the conductor, or nil when the phone handles it (Read screen, Gemini Live).
    public var controlPayload: [String: JSONValue]? {
        switch self {
        case .wake: return ["name": "wake"]
        case .module(let m): return ["name": "module", "arg": .string(m)]
        // The conductor treats cancel as "stop" on a finished draft and "end" anywhere else.
        case .stop: return ["name": "cancel"]
        case .verb(let v): return ["name": .string(v)]
        case .readScreen, .live: return nil
        }
    }

    public var label: String {
        switch self {
        case .wake: return "Wake"
        case .readScreen: return "Read screen"
        case .live: return "Gemini Live"
        case .module(let m): return JobTitles.title(for: m)
        case .stop: return "Stop"
        case .verb(let v): return v.prefix(1).uppercased() + v.dropFirst()
        }
    }
}

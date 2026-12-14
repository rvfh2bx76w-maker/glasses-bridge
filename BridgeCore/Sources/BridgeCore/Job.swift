import Foundation

/// Where a job stands. Unknown values from a newer server read as `.working`
/// rather than failing the whole message.
public enum JobStatus: String, Codable, Sendable, CaseIterable {
    case listening, capturing, describing, working, waiting, done, failed, stopped

    public init(serverValue: String?) {
        self = JobStatus(rawValue: (serverValue ?? "").lowercased()) ?? .working
    }

    public var isFinished: Bool { self == .done || self == .failed || self == .stopped }

    /// Plain words for the badge.
    public var label: String {
        switch self {
        case .listening: return "Listening"
        case .capturing: return "Taking photos"
        case .describing: return "Hearing you describe it"
        case .working: return "Working on it"
        case .waiting: return "Your turn"
        case .done: return "Done"
        case .failed: return "Didn't work"
        case .stopped: return "Stopped"
        }
    }

    /// Position on the progress track (listening ... done).
    public var stage: Int {
        switch self {
        case .listening: return 0
        case .capturing: return 1
        case .describing: return 2
        case .working: return 3
        case .waiting: return 4
        case .done, .failed, .stopped: return 5
        }
    }

    public static let stageCount = 6
}

public enum StepKind: String, Codable, Sendable, CaseIterable {
    case heard, photo, working, readback, asked, answer, result, error, info
    /// Something the app spoke that the server did not list (phone side only).
    case said

    public init(serverValue: String?) {
        self = StepKind(rawValue: (serverValue ?? "").lowercased()) ?? .info
    }
}

public enum StepOrigin: String, Codable, Sendable {
    case server, phone
}

public struct JobStep: Codable, Equatable, Sendable, Identifiable {
    public var at: Date
    public var kind: StepKind
    public var text: String
    /// Server path of a picture, for example "/jobs/<id>/photo-1.jpg".
    public var image: String?
    public var origin: StepOrigin

    public var id: String { "\(origin.rawValue)|\(at.timeIntervalSince1970)|\(kind.rawValue)|\(text)|\(image ?? "")" }

    public init(at: Date, kind: StepKind, text: String, image: String? = nil, origin: StepOrigin = .server) {
        self.at = at
        self.kind = kind
        self.text = text
        self.image = image
        self.origin = origin
    }
}

public struct Job: Codable, Equatable, Sendable, Identifiable {
    public static let localPrefix = "local-"

    public var id: String
    public var module: String
    public var title: String
    public var status: JobStatus
    public var started: Date
    public var updated: Date
    /// Steps as the server last listed them. Replaced on every update.
    public var steps: [JobStep]
    public var result: String?
    /// Steps only the phone saw (a local failure, a line it spoke on its own).
    /// Kept across server updates.
    public var localSteps: [JobStep]

    public init(id: String, module: String, title: String, status: JobStatus, started: Date, updated: Date,
                steps: [JobStep] = [], result: String? = nil, localSteps: [JobStep] = []) {
        self.id = id
        self.module = module
        self.title = title
        self.status = status
        self.started = started
        self.updated = updated
        self.steps = steps
        self.result = result
        self.localSteps = localSteps
    }

    public var isLocal: Bool { id.hasPrefix(Job.localPrefix) }

    /// Server and phone steps together, oldest first.
    public var timeline: [JobStep] {
        (steps + localSteps).enumerated().sorted { a, b in
            a.element.at == b.element.at ? a.offset < b.offset : a.element.at < b.element.at
        }.map(\.element)
    }

    public var images: [String] { timeline.compactMap(\.image) }

    /// The newest line of a kind, for the live card.
    public func latest(_ kinds: Set<StepKind>) -> JobStep? {
        timeline.last { kinds.contains($0.kind) }
    }

    /// Reads a `job` payload. Nil without an id.
    public static func decode(_ value: JSONValue, now: Date = Date()) -> Job? {
        guard let o = value.objectValue, let id = o.string("id"), !id.isEmpty else { return nil }
        let started = DateParsing.date(o["started"]) ?? DateParsing.date(o["updated"]) ?? now
        let updated = DateParsing.date(o["updated"]) ?? started
        let steps: [JobStep] = (o.array("steps") ?? []).compactMap { s in
            guard let so = s.objectValue else { return nil }
            let text = so.string("text") ?? ""
            let image = so.string("image").flatMap { $0.isEmpty ? nil : $0 }
            guard !text.isEmpty || image != nil else { return nil }
            return JobStep(at: DateParsing.date(so["at"]) ?? updated,
                           kind: StepKind(serverValue: so.string("kind")),
                           text: text, image: image, origin: .server)
        }
        let module = o.string("module") ?? ""
        var result: String?
        if let r = o["result"] {
            result = r.objectValue?.string("text") ?? r.stringValue
            if result?.isEmpty == true { result = nil }
        }
        return Job(id: id, module: module, title: o.string("title") ?? JobTitles.title(for: module),
                   status: JobStatus(serverValue: o.string("status")),
                   started: started, updated: updated, steps: steps, result: result)
    }
}

/// Default titles for module ids the app knows.
public enum JobTitles {
    public static func title(for module: String) -> String {
        switch module {
        case "list-it": return "List it"
        case "make-a-part": return "Make a part"
        case "read-screen": return "Read screen"
        case "": return "Job"
        default:
            return module.split(separator: "-").map { $0.prefix(1).uppercased() + $0.dropFirst() }.joined(separator: " ")
        }
    }
}

/// Server times may be ISO 8601 text or numbers (seconds or milliseconds).
public enum DateParsing {
    public static func date(_ v: JSONValue?) -> Date? {
        guard let v else { return nil }
        switch v {
        case .number(let d): return fromNumber(d)
        case .string(let s):
            if let d = Double(s) { return fromNumber(d) }
            return iso(s)
        default: return nil
        }
    }

    static func fromNumber(_ d: Double) -> Date? {
        guard d.isFinite, d > 0 else { return nil }
        // Anything past the year 5138 in seconds is really milliseconds.
        return Date(timeIntervalSince1970: d > 100_000_000_000 ? d / 1000 : d)
    }

    static func iso(_ s: String) -> Date? {
        let f1 = ISO8601DateFormatter()
        f1.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = f1.date(from: s) { return d }
        let f2 = ISO8601DateFormatter()
        f2.formatOptions = [.withInternetDateTime]
        if let d = f2.date(from: s) { return d }
        // "2026-12-14T10:00:00" with no zone: read as UTC, which is what the server writes.
        let f3 = ISO8601DateFormatter()
        f3.formatOptions = [.withFullDate, .withTime, .withColonSeparatorInTime, .withDashSeparatorInDate]
        f3.timeZone = TimeZone(identifier: "UTC")
        return f3.date(from: s)
    }
}

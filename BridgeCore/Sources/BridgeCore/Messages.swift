import Foundation

/// The conductor's `state` message: where the spoken flow is right now.
public struct ConductorState: Equatable, Sendable {
    public var phase: String
    public var module: String?
    public var moduleTitle: String?
    public var photos: Int
    public var minPhotos: Int
    public var maxPhotos: Int
    public var transcript: String
    public var jobID: String?
    public var question: String?
    public var options: [String]
    public var hint: String
    public var parked: Bool

    public init(phase: String = "idle", module: String? = nil, moduleTitle: String? = nil, photos: Int = 0,
                minPhotos: Int = 0, maxPhotos: Int = 0, transcript: String = "", jobID: String? = nil,
                question: String? = nil, options: [String] = [], hint: String = "", parked: Bool = false) {
        self.phase = phase
        self.module = module
        self.moduleTitle = moduleTitle
        self.photos = photos
        self.minPhotos = minPhotos
        self.maxPhotos = maxPhotos
        self.transcript = transcript
        self.jobID = jobID
        self.question = question
        self.options = options
        self.hint = hint
        self.parked = parked
    }

    public init(payload p: [String: JSONValue]) {
        self.init(phase: p.string("phase") ?? "idle",
                  module: p.string("module"),
                  moduleTitle: p.string("module_title"),
                  photos: p.int("photos") ?? 0,
                  minPhotos: p.int("min_photos") ?? 0,
                  maxPhotos: p.int("max_photos") ?? 0,
                  transcript: p.string("transcript") ?? "",
                  jobID: p.string("job_id"),
                  question: p.string("question"),
                  options: (p.array("options") ?? []).compactMap { $0.stringValue },
                  hint: p.string("hint") ?? "",
                  parked: p.bool("parked") ?? false)
    }

    public var isIdle: Bool { phase == "idle" }

    /// The job status this phase reads as, for a server that doesn't send `job` messages yet.
    public var jobStatus: JobStatus {
        switch phase {
        case "choose": return .listening
        case "capture": return .capturing
        case "describe": return .describing
        case "working", "sending": return .working
        case "readback", "confirm_go": return .waiting
        case "failed": return .failed
        case "idle": return .done
        default: return .working
        }
    }
}

/// `screen.result` on /glasses.
public struct ScreenResult: Equatable, Sendable {
    public var ok: Bool
    public var text: String
    public var error: String?
    /// True when the server already spoke the result on /control.
    public var spoken: Bool

    public init(ok: Bool, text: String, error: String?, spoken: Bool) {
        self.ok = ok
        self.text = text
        self.error = error
        self.spoken = spoken
    }

    public init(payload p: [String: JSONValue]) {
        ok = p.string("state") == "done"
        text = p.string("text") ?? ""
        error = p.string("error").flatMap { $0.isEmpty ? nil : $0 }
        spoken = p.bool("spoken") ?? false
    }

    /// What to say when the server didn't.
    public var spokenLine: String {
        if !ok { return "Read screen didn't work. " + (error ?? "No reason given.") }
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty ? "I didn't find any text on that screen." : t
    }
}

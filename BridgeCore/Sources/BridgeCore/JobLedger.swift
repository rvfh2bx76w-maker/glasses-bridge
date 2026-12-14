import Foundation

/// The job history the app shows and keeps on disk. Pure value type: every
/// rule for merging server updates, history and phone-only steps lives here.
public struct JobLedger: Codable, Equatable, Sendable {
    public enum Change: Equatable, Sendable {
        case inserted, updated, ignoredStale
    }

    /// Newest first (by start time).
    public private(set) var jobs: [Job] = []
    public var limit: Int

    /// A phone-made job is replaced by the server's own job for the same module
    /// when the server's starts within this many seconds of it.
    public static let adoptWindow: TimeInterval = 90
    /// A finished job stays on the Now card this long.
    public static let lingerAfterFinish: TimeInterval = 10 * 60
    /// A phone step that the server also lists within this many seconds is dropped.
    public static let duplicateWindow: TimeInterval = 20

    public init(jobs: [Job] = [], limit: Int = 200) {
        self.limit = max(1, limit)
        self.jobs = []
        for j in jobs { _ = apply(j) }
    }

    public func job(id: String) -> Job? { jobs.first { $0.id == id } }

    /// Applies one `job` message. The same id is an update; an update older
    /// than what is stored is ignored, so messages arriving out of order or a
    /// history fetch landing after a live update can't roll a job back.
    @discardableResult
    public mutating func apply(_ incoming: Job) -> Change {
        var job = incoming
        if let i = jobs.firstIndex(where: { $0.id == job.id }) {
            let old = jobs[i]
            if job.updated < old.updated { return .ignoredStale }
            job.localSteps = old.localSteps
            job.localSteps = JobLedger.withoutDuplicates(job.localSteps, of: job.steps)
            jobs[i] = job
            sort()
            return .updated
        }
        if !job.isLocal, let li = adoptableLocalIndex(for: job) {
            let local = jobs.remove(at: li)
            job.localSteps = JobLedger.withoutDuplicates(local.localSteps + local.steps.map {
                var s = $0; s.origin = .phone; return s
            }, of: job.steps)
        }
        jobs.append(job)
        sort()
        trim()
        return .inserted
    }

    /// Applies a whole history list (from /jobs.json).
    public mutating func applyHistory(_ list: [Job]) {
        for j in list { apply(j) }
    }

    /// Adds a phone-only step to a job. Skipped when the server already lists
    /// the same line, so nothing shows twice.
    @discardableResult
    public mutating func addLocalStep(_ step: JobStep, to id: String) -> Bool {
        guard let i = jobs.firstIndex(where: { $0.id == id }) else { return false }
        var s = step
        s.origin = .phone
        let all = jobs[i].steps + jobs[i].localSteps
        if all.contains(where: { JobLedger.same($0, s) }) { return false }
        jobs[i].localSteps.append(s)
        if s.at > jobs[i].updated && jobs[i].isLocal { jobs[i].updated = s.at }
        return true
    }

    /// Starts a job the phone runs itself (Read screen, or a step the server
    /// has not described yet). Returns its id.
    @discardableResult
    public mutating func startLocal(module: String, title: String? = nil, status: JobStatus,
                                    now: Date = Date(), firstStep: JobStep? = nil) -> String {
        let id = Job.localPrefix + UUID().uuidString.lowercased()
        var job = Job(id: id, module: module, title: title ?? JobTitles.title(for: module),
                      status: status, started: now, updated: now)
        if var s = firstStep { s.origin = .phone; job.localSteps = [s] }
        jobs.append(job)
        sort()
        trim()
        return id
    }

    /// Moves a phone-run job along.
    public mutating func updateLocal(id: String, status: JobStatus? = nil, result: String? = nil,
                                     step: JobStep? = nil, now: Date = Date()) {
        guard let i = jobs.firstIndex(where: { $0.id == id }) else { return }
        if let status { jobs[i].status = status }
        if let result { jobs[i].result = result }
        if var s = step {
            s.origin = .phone
            jobs[i].localSteps.append(s)
        }
        jobs[i].updated = max(jobs[i].updated, now)
    }

    /// The job for the Now card: the most recently updated unfinished one, or
    /// the last finished one for a few minutes so its result stays in view.
    public func current(now: Date = Date()) -> Job? {
        if let active = jobs.filter({ !$0.status.isFinished }).max(by: { $0.updated < $1.updated }) {
            return active
        }
        guard let last = jobs.max(by: { $0.updated < $1.updated }),
              now.timeIntervalSince(last.updated) <= JobLedger.lingerAfterFinish else { return nil }
        return last
    }

    /// The unfinished job a phone-only line belongs to, if any.
    public func activeJobID() -> String? {
        jobs.filter { !$0.status.isFinished }.max(by: { $0.updated < $1.updated })?.id
    }

    /// Marks phone-run jobs that never finished (the app was closed mid-way) as
    /// stopped, so they don't sit on the Now card forever after a relaunch.
    public mutating func closeAbandonedLocalJobs(olderThan age: TimeInterval = 5 * 60, now: Date = Date()) {
        for i in jobs.indices where jobs[i].isLocal && !jobs[i].status.isFinished
            && now.timeIntervalSince(jobs[i].updated) > age {
            jobs[i].status = .stopped
        }
    }

    public mutating func removeAll() { jobs = [] }

    // MARK: Rules

    private func adoptableLocalIndex(for job: Job) -> Int? {
        jobs.firstIndex { j in
            j.isLocal && j.module == job.module && !j.module.isEmpty
                && abs(job.started.timeIntervalSince(j.started)) <= JobLedger.adoptWindow
        }
    }

    static func same(_ a: JobStep, _ b: JobStep) -> Bool {
        norm(a.text) == norm(b.text) && a.image == b.image
            && abs(a.at.timeIntervalSince(b.at)) <= duplicateWindow
    }

    static func withoutDuplicates(_ local: [JobStep], of server: [JobStep]) -> [JobStep] {
        local.filter { l in !server.contains { same($0, l) } }
    }

    static func norm(_ s: String) -> String {
        s.lowercased().split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
            .trimmingCharacters(in: .punctuationCharacters)
    }

    private mutating func sort() {
        jobs.sort { $0.started == $1.started ? $0.id > $1.id : $0.started > $1.started }
    }

    private mutating func trim() {
        if jobs.count > limit { jobs.removeLast(jobs.count - limit) }
    }
}

/// One line in the running conversation log on the Now screen: everything the
/// phone heard, spoke or ran into, in order, so nothing is lost even outside a job.
public struct ActivityItem: Codable, Equatable, Sendable, Identifiable {
    public enum Kind: String, Codable, Sendable {
        case heard, said, error, info, button, sent
    }

    public var id: String
    public var at: Date
    public var kind: Kind
    public var text: String
    public var jobID: String?

    public init(at: Date = Date(), kind: Kind, text: String, jobID: String? = nil, id: String = UUID().uuidString) {
        self.id = id
        self.at = at
        self.kind = kind
        self.text = text
        self.jobID = jobID
    }
}

public struct ActivityLog: Codable, Equatable, Sendable {
    public private(set) var items: [ActivityItem] = []
    public var limit: Int

    public init(limit: Int = 300) { self.limit = max(1, limit) }

    /// Adds a line; a line equal to the previous one within 2 seconds is folded
    /// into it (speech partials, double taps).
    public mutating func add(_ item: ActivityItem) {
        if let last = items.last, last.kind == item.kind, last.text == item.text,
           item.at.timeIntervalSince(last.at) < 2 {
            return
        }
        items.append(item)
        if items.count > limit { items.removeFirst(items.count - limit) }
    }

    public func recent(_ n: Int) -> [ActivityItem] { Array(items.suffix(max(0, n))) }

    public mutating func removeAll() { items = [] }
}

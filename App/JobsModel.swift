import Foundation
import BridgeCore

/// The job history and the running conversation, kept on disk so they survive
/// a relaunch. Thin wrapper around the tested `JobLedger` and `ActivityLog`.
@MainActor
final class JobsModel: ObservableObject {
    @Published private(set) var ledger: JobLedger
    @Published private(set) var activity: ActivityLog
    /// Where the spoken flow is, from the conductor's `state` messages.
    @Published var conductor = ConductorState()
    /// Bumped every 30 s so "finished 3 min ago" and the Now card's linger stay current.
    @Published private(set) var clock = Date()

    private var saveTask: Task<Void, Never>?
    private var clockTask: Task<Void, Never>?
    private let file: URL

    private struct Saved: Codable {
        var ledger: JobLedger
        var activity: ActivityLog
    }

    init() {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("GlassesBridge", isDirectory: true)
        try? FileManager.default.createDirectory(at: base, withIntermediateDirectories: true)
        file = base.appendingPathComponent("history.json")
        if let data = try? Data(contentsOf: file), let saved = try? JSONDecoder().decode(Saved.self, from: data) {
            ledger = saved.ledger
            activity = saved.activity
        } else {
            ledger = JobLedger()
            activity = ActivityLog()
        }
        ledger.closeAbandonedLocalJobs()
        clockTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 30_000_000_000)
                self?.clock = Date()
            }
        }
    }

    var jobs: [Job] { ledger.jobs }
    var current: Job? { ledger.current(now: clock > Date() ? clock : Date()) }
    func job(id: String) -> Job? { ledger.job(id: id) }

    // MARK: Server

    @discardableResult
    func apply(_ job: Job) -> JobLedger.Change {
        let change = ledger.apply(job)
        if change != .ignoredStale { save() }
        return change
    }

    func applyHistory(_ list: [Job]) {
        ledger.applyHistory(list)
        save()
    }

    // MARK: Phone side

    /// A line in the conversation log, and in a job's timeline when `step` is given.
    func log(_ kind: ActivityItem.Kind, _ text: String, step: StepKind? = nil, jobID: String? = nil, image: String? = nil) {
        let id = jobID ?? ledger.activeJobID()
        activity.add(ActivityItem(kind: kind, text: text, jobID: id))
        if let step, let id {
            ledger.addLocalStep(JobStep(at: Date(), kind: step, text: text, image: image, origin: .phone), to: id)
        }
        save()
    }

    func startLocal(module: String, status: JobStatus, firstStep: String) -> String {
        let id = ledger.startLocal(module: module, status: status,
                                   firstStep: JobStep(at: Date(), kind: .info, text: firstStep, origin: .phone))
        save()
        return id
    }

    func updateLocal(_ id: String, status: JobStatus? = nil, result: String? = nil, step: StepKind? = nil, text: String? = nil) {
        var s: JobStep?
        if let step, let text { s = JobStep(at: Date(), kind: step, text: text, origin: .phone) }
        ledger.updateLocal(id: id, status: status, result: result, step: s)
        save()
    }

    func clearHistory() {
        ledger.removeAll()
        activity.removeAll()
        save()
    }

    // MARK: Disk

    private func save() {
        saveTask?.cancel()
        let snapshot = Saved(ledger: ledger, activity: activity)
        let file = self.file
        saveTask = Task.detached(priority: .utility) {
            try? await Task.sleep(nanoseconds: 400_000_000)
            guard !Task.isCancelled, let data = try? JSONEncoder().encode(snapshot) else { return }
            try? data.write(to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        }
    }
}

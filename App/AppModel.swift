import Foundation
import Combine
import UIKit
import MWDATCore
import BridgeCore

/// Ties the glasses, the links to EVO-X1, the job history and the voice
/// together. One instance for the app's life, shared with Siri and Shortcuts
/// (App Intents), which may start the app in the background.
@MainActor
final class AppModel: ObservableObject {
    static let shared = AppModel()

    let glasses = GlassesModel()
    let voice = VoiceController()
    let live = GeminiLiveController()
    let connection = ConnectionManager()
    let jobs = JobsModel()
    let setup = SetupModel()
    let log = DebugLog.shared
    private(set) lazy var announce = Announcements(voice: voice, jobs: jobs)

    @Published private(set) var readScreenBusy = false
    @Published private(set) var lastScreenText: String?
    /// Bumped for every command sent, so the screen can give a haptic tick.
    @Published private(set) var commandCount = 0

    private var started = false
    private var bag: Set<AnyCancellable> = []
    private var batteryWarned = 100   // the lowest battery mark already spoken (20 or 10)
    private var readJobID: String?
    private var readTimeout: Task<Void, Never>?
    private var streamForReadScreen = false
    private var streamForConductor = false
    private var streamForLive = false
    private var helloTask: Task<Void, Never>?
    private var logForwarder: Task<Void, Never>?
    private var forwardedUpTo = Date.distantPast
    private var voiceModeBeforeLive: String?

    private static var toolkitConfigured = false

    private init() {
        AppModel.configureToolkit()
    }

    /// Configure the Meta toolkit once, before anything touches it.
    static func configureToolkit() {
        guard !toolkitConfigured else { return }
        toolkitConfigured = true
        do { try Wearables.configure() } catch { NSLog("[bridge] DAT configure failed: \(error)") }
    }

    static var appVersion: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "?"
    }

    static var buildNumber: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "?"
    }

    // MARK: Start

    func start() {
        guard !started else { return }
        started = true
        log.add("app", "start \(AppModel.appVersion) (\(AppModel.buildNumber))")

        glasses.media = connection.mediaSender
        glasses.onPhoto = { [weak self] data in self?.photoTaken(data) }
        glasses.onLiveFrame = { [weak self] jpeg in
            guard let self, self.live.state == .live, self.live.visionEnabled else { return }
            self.live.sendJPEG(jpeg)
        }
        glasses.onStats = { [weak self] in
            guard let self else { return }
            _ = self.connection.sendMedia("stats", self.glasses.statsPayload)
        }
        glasses.onDonned = { [weak self] in self?.voice.glassesPutOn() }
        glasses.onSessionEnded = { [weak self] in
            guard let self else { return }
            self.voice.sessionEnded()
            self.streamForConductor = false
            self.streamForReadScreen = false
            self.streamForLive = false
        }
        glasses.onReadyChanged = { [weak self] ready in
            guard let self, ready else { return }
            Task { await self.voice.arm("glasses found") }
            if self.live.state == .live && self.live.visionEnabled {
                Task { await self.startLiveVisionIfNeeded() }
            }
            self.setup.refreshSoon()
        }

        voice.attach(glasses)
        voice.onInput = { [weak self] payload, words in self?.glassesInput(payload, words) }
        voice.onSpeech = { [weak self] text, final, source in self?.heard(text, final: final, source: source) }
        voice.onInvoked = { [weak self] in
            guard let self else { return }
            Task { _ = await self.perform(.wake, from: "Hey Meta") }
        }
        voice.onCapabilities = { [weak self] in self?.sendCapabilitiesSoon() }

        live.onBeforeStart = { [weak self] in
            guard let self else { return }
            self.voiceModeBeforeLive = self.voice.listenMode
            self.voice.stopSpeaking()
            self.voice.setListening("off")
            if self.live.visionEnabled && self.glasses.glassesReady {
                Task { await self.startLiveVisionIfNeeded() }
            }
        }
        live.onAfterStop = { [weak self] in
            guard let self else { return }
            if self.streamForLive && !self.streamForConductor && !self.readScreenBusy {
                self.glasses.stopStream()
            }
            self.streamForLive = false
            if let prev = self.voiceModeBeforeLive, prev != "off" {
                self.voice.setListening(prev)
            }
            self.voiceModeBeforeLive = nil
        }

        connection.controlHello = { [weak self] in self?.controlHello() ?? [:] }
        connection.mediaHello = {
            ["app": "glasses-bridge-ios", "version": .string(AppModel.appVersion),
             "video": ["codec": "hvc1", "fps": 15]]
        }
        connection.onControl = { [weak self] e in self?.controlMessage(e) }
        connection.onMedia = { [weak self] e in self?.mediaMessage(e) }
        connection.onControlUp = { [weak self] in
            guard let self else { return }
            Task { await self.refreshJobs() }
        }

        glasses.$registration.removeDuplicates().sink { [weak self] reg in
            guard let self, reg == .registered else { return }
            Task { await self.voice.arm("registered") }
        }.store(in: &bag)

        // Say it once when the glasses battery drops past 20 % and again past 10 %,
        // so they don't just go dark in the middle of a job.
        glasses.$battery.removeDuplicates().sink { [weak self] level in
            guard let self, let level else { return }
            if level > 25 { self.batteryWarned = 100; return }
            for mark in [20, 10] where level <= mark && self.batteryWarned > mark {
                self.batteryWarned = mark
                self.announce.problem("Glasses battery is at \(level) percent.")
                break
            }
        }.store(in: &bag)

        setup.bind(self)
        glasses.start()
        connection.start()
        forwardPhoneLog()
    }

    /// The app came to the front.
    func becameActive() {
        start()
        connection.reconnectNow()
        Task { await voice.arm("foreground") }
        Task { await refreshJobs() }
        setup.refreshSoon()
    }

    func handle(url: URL) -> Bool {
        guard let c = AppCommand.parse(url) else { return false }
        Task { _ = await perform(c, from: "link") }
        return true
    }

    // MARK: Commands (buttons, Siri, Shortcuts, Action button, links)

    /// Runs a command. Returns a short failure line, or nil when it went out.
    @discardableResult
    func perform(_ c: AppCommand, from source: String) async -> String? {
        start()
        announce.userActed()
        commandCount += 1
        jobs.log(.sent, "\(c.label) (\(source))")
        blog("cmd", "\(c.label) from \(source)")
        switch c {
        case .readScreen:
            return await readScreen()
        case .live:
            toggleGeminiLive()
            return nil
        case .stop:
            if live.state.isActive { live.stop() }
            voice.stopSpeaking()
            if readScreenBusy, let id = readJobID { finishRead(id, status: .stopped, line: "Stopped.") }
        case .wake, .module:
            Task { await voice.arm("command") }
        case .verb:
            break
        }
        guard let payload = c.controlPayload else { return nil }
        if await connection.waitForControl(seconds: 8) {
            connection.sendControl("cmd", payload)
            return nil
        }
        let line = unreachableLine()
        announce.problem(line)
        return line
    }

    func toggleGeminiLive() {
        start()
        live.toggle(url: connection.endpoints.live, token: connection.token)
    }

    func toggleLiveVision() {
        start()
        live.visionEnabled.toggle()
        blog("live", "vision \(live.visionEnabled ? "enabled" : "disabled")")
        if live.visionEnabled {
            Task { await startLiveVisionIfNeeded(announceIfUnavailable: true) }
        } else if streamForLive && !streamForConductor && !readScreenBusy {
            glasses.stopStream()
            streamForLive = false
        }
    }

    private func startLiveVisionIfNeeded(announceIfUnavailable: Bool = false) async {
        guard live.visionEnabled else { return }
        if glasses.streamRunning { return }
        guard glasses.glassesReady else {
            if announceIfUnavailable { announce.problem("Glasses not connected.") }
            return
        }
        let r = await glasses.startStream()
        if r == .running {
            streamForLive = true
            blog("live", "glasses camera stream started for live vision")
        } else if announceIfUnavailable {
            announceVideo(r)
        }
    }

    /// A tapped answer to the conductor's question (same path as a spoken one).
    func answer(_ text: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        announce.userActed()
        commandCount += 1
        jobs.log(.sent, "Answered: \(t)")
        // No seq: a tap is never a repeat of a spoken utterance.
        if connection.sendControl("speech", ["text": .string(t), "final": true, "source": "tap"], queueIfOffline: true) { return }
        Task { [weak self] in
            guard let self else { return }
            if await self.connection.waitForControl(seconds: 10) { return }
            self.announce.problem(self.unreachableLine())
        }
    }

    private func unreachableLine() -> String {
        if !connection.networkUp { return "This iPhone has no network." }
        switch connection.reach {
        case .reachable(let r) where !r.allowed:
            return "EVO-X1 won't let this iPhone in. Check the Tailscale login."
        case .reachable:
            return "The link to EVO-X1 is down. Still trying."
        case .wrongService:
            return "The server address in Settings isn't Glasses Bridge."
        default:
            return "Can't reach EVO-X1. Check that Tailscale is on."
        }
    }

    // MARK: Glasses to server

    private func glassesInput(_ payload: [String: JSONValue], _ words: String) {
        announce.userActed()
        jobs.log(.button, words)
        if connection.sendControl("input", payload, queueIfOffline: true) { return }
        // Not connected: it waits up to 15 s for the link. Say so if it doesn't come back.
        Task { [weak self] in
            guard let self else { return }
            if await self.connection.waitForControl(seconds: 10) { return }
            self.announce.problem(self.unreachableLine())
        }
    }

    private func heard(_ text: String, final: Bool, source: String) {
        let seq = voice.speechSeq
        connection.sendControl("speech", ["text": .string(text), "final": .bool(final), "seq": .number(Double(seq)),
                                          "source": .string(source)], queueIfOffline: final)
        if final {
            announce.userActed()
            jobs.log(.heard, text, step: announce.serverListsSteps ? nil : .heard)
        }
    }

    private func photoTaken(_ jpeg: Data) {
        if live.state == .live {
            live.sendJPEG(jpeg)
        }
        // Photos go to the conductor only while it is collecting them.
        let phase = jobs.conductor.phase
        guard phase == "capture" || phase == "choose" else { return }
        let pts = Int64(Date().timeIntervalSince1970 * 1_000_000)
        if !connection.controlLink.sendBinary(MediaSender.photoFrame(jpeg, pts: pts)) {
            // The link to EVO-X1 is down right now: the photo never left the phone.
            announce.problem("That photo didn't reach the server. Take it again once I'm reconnected.")
            return
        }
        if !announce.serverListsSteps {
            // An older server doesn't list photos in the job; keep a copy for the timeline.
            let path = "phone:/photos/\(UUID().uuidString).jpg"
            Task { await ImageStore.shared.store(jpeg, path: path) }
            jobs.log(.info, "Photo taken", step: .photo, image: path)
        }
    }

    private func controlHello() -> [String: JSONValue] {
        ["app": "glasses-bridge-ios", "version": .string(AppModel.appVersion), "build": .string(AppModel.buildNumber),
         "capabilities": .object(capabilities()), "features": ["jobs", "welcome", "say"]]
    }

    /// What the phone can do, plus when this copy's signing runs out, so the
    /// glasses can warn a day ahead.
    private func capabilities() -> [String: JSONValue] {
        var caps = voice.capabilities
        if let end = SetupModel.signingExpires { caps["signing_expires"] = .number(end.timeIntervalSince1970) }
        return caps
    }

    /// Every 2 s, the new speech, glasses and controls lines go to the server's bridge.log,
    /// so a problem on the glasses can be read on EVO-X1 without the phone in hand.
    private func forwardPhoneLog() {
        logForwarder?.cancel()
        logForwarder = Task { [weak self] in
            let areas: Set<String> = ["speech", "glasses", "controls"]
            let f = DateFormatter()
            f.dateFormat = "HH:mm:ss.SSS"
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                guard let self, !Task.isCancelled else { return }
                let fresh = self.log.lines.filter { $0.at > self.forwardedUpTo && areas.contains($0.area) }.suffix(50)
                guard let last = fresh.last else { continue }
                let lines = fresh.map { JSONValue.string("\(f.string(from: $0.at)) [\($0.area)] \($0.text)") }
                if self.connection.sendControl("log", ["lines": .array(Array(lines))]) {
                    self.forwardedUpTo = last.at
                }
            }
        }
    }

    private func sendCapabilitiesSoon() {
        helloTask?.cancel()
        helloTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 300_000_000)
            guard !Task.isCancelled, let self else { return }
            self.connection.sendControl("hello", self.controlHello())
        }
    }

    // MARK: Server to phone

    private func controlMessage(_ e: Envelope) {
        let p = e.payload
        switch e.type {
        case "welcome":
            let w = ServerWelcome(payload: p)
            connection.noteWelcome(w)
            announce.serverListsSteps = w.has("jobs")
            blog("control", "welcome from server \(w.serverVersion), modules \(w.modules.map(\.id).joined(separator: ", "))")
        case "job":
            if let job = Job.decode(.object(p)) { jobs.apply(job) }
        case "say":
            announce.server(p.string("text") ?? "", interrupt: p.bool("interrupt") ?? true)
        case "chime":
            voice.chime(p.string("name") ?? "ok")
        case "listen":
            voice.setListening(p.string("mode") ?? "off")
        case "capture":
            if p.string("action") == "photo" { Task { await capturePhoto() } }
        case "stream":
            let on = p.bool("on") ?? false
            Task { await setStream(on) }
        case "state":
            jobs.conductor = ConductorState(payload: p)
        case "notify":
            announce.notify(title: p.string("title") ?? "Glasses Bridge", body: p.string("body") ?? "",
                            onlyIfBackground: p.bool("only_if_background") ?? true)
        case "pong":
            break
        default:
            blog("control", "unknown message \(e.type)")
        }
    }

    private func mediaMessage(_ e: Envelope) {
        switch e.type {
        case "screen.result":
            readScreenResult(ScreenResult(payload: e.payload))
        default:
            break
        }
    }

    private func capturePhoto() async {
        if !glasses.streamRunning {
            let r = await glasses.startStream()
            guard r == .running else { announceVideo(r); return }
            streamForConductor = true
            try? await Task.sleep(nanoseconds: 1_200_000_000)
        }
        if !glasses.takePhoto() { announce.problem("The glasses didn't take a photo.") }
    }

    private func setStream(_ on: Bool) async {
        if on {
            guard !glasses.streamRunning else { return }
            let r = await glasses.startStream()
            if r == .running { streamForConductor = true } else { announceVideo(r) }
        } else if streamForConductor && !readScreenBusy {
            glasses.stopStream()
            streamForConductor = false
        }
    }

    private func announceVideo(_ r: GlassesModel.VideoStart, jobID: String? = nil) {
        switch r {
        case .running: break
        case .noGlasses: announce.problem("Glasses not connected.", jobID: jobID)
        case .notAllowed: announce.problem("The glasses camera isn't allowed. Allow it in Meta AI.", jobID: jobID)
        case .failed: announce.problem("Video didn't start.", jobID: jobID)
        }
    }

    // MARK: Read screen

    /// Point the glasses at a screen and hold still: the server keeps the next
    /// 2 seconds of video, stacks the frames to remove moiré, and reads the text.
    private func readScreen() async -> String? {
        guard !readScreenBusy else { return nil }
        readScreenBusy = true
        let id = jobs.startLocal(module: "read-screen", status: .capturing, firstStep: "Getting the camera ready.")
        readJobID = id

        let wasRunning = glasses.streamRunning
        let r = await glasses.startStream()
        guard r == .running else {
            let line: String
            switch r {
            case .noGlasses: line = "Glasses not connected."
            case .notAllowed: line = "The glasses camera isn't allowed. Allow it in Meta AI."
            default: line = "Video didn't start."
            }
            finishRead(id, status: .failed, line: line, problem: true)
            return line
        }
        if !wasRunning { streamForReadScreen = true }
        guard await connection.waitForMedia(seconds: 8) else {
            let line = unreachableLine()
            finishRead(id, status: .failed, line: line, problem: true)
            return line
        }
        guard await glasses.waitForFrames(seconds: 4) else {
            let line = "Video didn't start. No picture came from the glasses."
            finishRead(id, status: .failed, line: line, problem: true)
            return line
        }
        voice.chime("listen")
        voice.say("Hold still.", interrupt: true)
        _ = connection.sendMedia("screen.capture", ["seconds": 2])
        jobs.updateLocal(id, status: .capturing, step: .info, text: "Hold still for 2 seconds.")
        readTimeout?.cancel()
        readTimeout = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 2_300_000_000)
            guard let self, !Task.isCancelled, self.readJobID == id else { return }
            self.jobs.updateLocal(id, status: .working, step: .working, text: "Reading the screen…")
            try? await Task.sleep(nanoseconds: 75_000_000_000)
            guard !Task.isCancelled, self.readJobID == id else { return }
            self.finishRead(id, status: .failed, line: "Read screen got no answer from EVO-X1.", problem: true)
        }
        return nil
    }

    private func readScreenResult(_ r: ScreenResult) {
        guard let id = readJobID else {
            // A read started from the server's own page: still keep the text.
            if r.ok { lastScreenText = r.text }
            return
        }
        if r.ok {
            lastScreenText = r.text
            jobs.updateLocal(id, status: .done, result: r.text.isEmpty ? "(no text found)" : r.text,
                             step: .result, text: r.text.isEmpty ? "No text found." : "Read \(r.text.count) characters.")
            if !r.spoken { announce.result(r.spokenLine, jobID: id) }
            closeRead()
        } else {
            jobs.updateLocal(id, status: .failed, step: .error, text: r.error ?? "It didn't work.")
            if !r.spoken { announce.problem("Read screen didn't work.", jobID: id) }
            closeRead()
        }
    }

    private func finishRead(_ id: String, status: JobStatus, line: String, problem: Bool = false) {
        jobs.updateLocal(id, status: status)
        if problem { announce.problem(line, jobID: id) } else { jobs.log(.info, line, step: .info, jobID: id) }
        closeRead()
    }

    private func closeRead() {
        readTimeout?.cancel()
        readTimeout = nil
        readJobID = nil
        readScreenBusy = false
        if streamForReadScreen && !streamForConductor {
            glasses.stopStream()
        }
        streamForReadScreen = false
    }

    // MARK: History

    func refreshJobs() async {
        guard let list = await connection.fetchJobs() else { return }
        jobs.applyHistory(list)
    }
}

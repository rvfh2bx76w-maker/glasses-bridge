import Foundation
import AVFoundation
import Speech
import UIKit
import MWDATCore
import MWDATInputs
import MWDATSpeech
import BridgeCore

/// The glasses' ears, mouth and buttons on the phone side.
///
/// The phone makes no decisions: what a tap means, when a capture is over and
/// what to say back are all decided by the conductor on EVO-X1. This class
///   - keeps a device session armed with Inputs (temple touchpad) in standby,
///     and re-arms it when the glasses are put back on or the session drops,
///     so a double tap works without opening the app,
///   - listens with the glasses' own speech recognizer (or the iPhone's, as a
///     backup) when the conductor asks, restarting it before its one-minute stop,
///   - speaks lines and plays tones through the glasses,
///   - answers "Hey Meta, start Glasses Bridge" (needs a release-channel build).
@MainActor
final class VoiceController: NSObject, ObservableObject {
    enum Ears: String { case glasses, phone, none }

    @Published private(set) var buttons = "off"           // Inputs state, in words
    @Published private(set) var buttonsActive = false
    @Published private(set) var ears: Ears = .none
    @Published private(set) var listenMode = "off"
    @Published private(set) var heyMeta = "off"
    @Published private(set) var speaking = false
    @Published private(set) var lastSaid = ""
    @Published private(set) var lastHeard = ""
    @Published private(set) var problem: String?
    @Published private(set) var standbyArmed = false

    /// A touchpad or button event for the conductor.
    var onInput: (([String: JSONValue], String) -> Void)?
    /// Something heard: (text, final, source).
    var onSpeech: ((String, Bool, String) -> Void)?
    /// "Hey Meta, start Glasses Bridge".
    var onInvoked: (() -> Void)?
    /// Inputs, speech or Hey Meta changed: send capabilities again.
    var onCapabilities: (() -> Void)?

    private weak var glasses: GlassesModel?
    private let synth = AVSpeechSynthesizer()

    // Glasses (DAT) pieces, all tied to one armed session.
    private var armedSession: DeviceSession?
    private var inputs: Inputs?
    private var inputsTask: Task<Void, Never>?
    private var inputTokens: [any AnyListenerToken] = []
    private var glassesSpeech: Speech?
    private var speechTokens: [any AnyListenerToken] = []
    private var invocations: VoiceInvocationsStream?
    private var invocationTokens: [any AnyListenerToken] = []
    private var arming = false
    private var rearmTask: Task<Void, Never>?
    private var rearmBackoff = Backoff(jitter: 0.1)
    private var everActive = false

    // Speech keep-alive (both recognizers stop by themselves after about a minute).
    private let keepAlive = SpeechKeepAlive()
    private var listenStartedAt: Date?
    private var lastWordsAt: Date?
    private var keepAliveTask: Task<Void, Never>?
    private var lastRestart = Date.distantPast

    // Phone recognizer, used when the glasses' speech isn't available.
    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
    private let engine = AVAudioEngine()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var recognition: SFSpeechRecognitionTask?
    private var phoneText = ""
    private var recognitionGen = 0
    private var endpointTask: Task<Void, Never>?
    private var resumePhoneAfterSpeech = false
    /// Dictation switched to the iPhone recognizer because the glasses sent no words.
    private var phoneOverride = false
    private var dictationWatch: Task<Void, Never>?
    private var heardSinceListen = false
    private var restartAfterSpeaking = false
    private var lastSaidAt = Date.distantPast

    // One number per utterance so the conductor can drop a repeat of the same one.
    private var seq = 0
    private var quietUntil = Date.distantPast
    private var chimes: [String: AVAudioPlayer] = [:]
    private var audioListening = false
    private var releaseTask: Task<Void, Never>?
    private var speakWatchdog: Task<Void, Never>?
    private var speechGen = 0

    var handsFreeEnabled: Bool { UserDefaults.standard.object(forKey: "handsFree") as? Bool ?? true }

    func attach(_ glasses: GlassesModel) {
        guard self.glasses == nil else { return }
        self.glasses = glasses
        synth.delegate = self
        useAudio(listening: false)
    }

    var capabilities: [String: JSONValue] {
        ["inputs": .bool(buttonsActive), "speech": .string(ears.rawValue),
         "voice_invocation": .bool(heyMeta == "on"), "tts": true, "standby": .bool(standbyArmed)]
    }

    // MARK: Standby

    /// Arms the glasses for hands-free use: a device session with Inputs and
    /// Speech attached, ready for a double tap. Safe to call often.
    func arm(_ reason: String) async {
        guard handsFreeEnabled, let g = glasses, g.registration == .registered, !arming else { return }
        if let s = armedSession, s.state == .started, inputs != nil, glassesSpeech != nil || ears == .phone { return }
        arming = true
        defer { arming = false }
        blog("controls", "arming (\(reason))")
        let session: DeviceSession
        do {
            session = try await g.controlSession()
        } catch {
            buttons = "glasses not connected"
            buttonsActive = false
            standbyArmed = false
            blog("controls", "arm failed: \(error.localizedDescription)")
            if g.glassesReady { scheduleRearm("session didn't start") }
            onCapabilities?()
            return
        }
        if armedSession !== session { forgetSessionPieces() }
        armedSession = session
        addInputs(session)
        await addSpeech(session)
        startInvocations()
        standbyArmed = inputs != nil
        if standbyArmed { rearmBackoff.reset() }
        onCapabilities?()
        applyListening()
    }

    /// The session ended: everything hanging off it is gone. Arm again soon.
    func sessionEnded() {
        forgetSessionPieces()
        armedSession = nil
        standbyArmed = false
        buttons = "off"
        buttonsActive = false
        onCapabilities?()
        scheduleRearm("session ended")
    }

    /// Glasses put back on: Inputs stop delivering after that, so re-add them.
    func glassesPutOn() {
        guard let s = armedSession, s.state == .started else {
            Task { await arm("put back on") }
            return
        }
        blog("controls", "re-arming buttons after the glasses were put back on")
        dropInputs()
        try? s.removeInputs()
        addInputs(s)
        standbyArmed = inputs != nil
        onCapabilities?()
    }

    func stopStandby() {
        rearmTask?.cancel()
        forgetSessionPieces()
        armedSession = nil
        standbyArmed = false
        buttons = "off"
        buttonsActive = false
        onCapabilities?()
    }

    private func scheduleRearm(_ why: String) {
        guard handsFreeEnabled else { return }
        rearmTask?.cancel()
        let delay = rearmBackoff.next()
        blog("controls", "re-arm in \(Int(delay)) s (\(why))")
        rearmTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
            guard !Task.isCancelled, let self, self.glasses?.glassesReady == true else { return }
            await self.arm("retry after \(why)")
        }
    }

    private func forgetSessionPieces() {
        dropInputs()
        dropSpeech()
        if invocations != nil {
            invocations?.stop()
            invocations = nil
            let old = invocationTokens
            invocationTokens = []
            Task { for t in old { await t.cancel() } }
            heyMeta = "off"
        }
    }

    private func dropInputs() {
        inputsTask?.cancel()
        inputsTask = nil
        let old = inputTokens
        inputTokens = []
        Task { for t in old { await t.cancel() } }
        inputs = nil
        buttonsActive = false
    }

    private func dropSpeech() {
        glassesSpeech?.stop()
        glassesSpeech = nil
        let old = speechTokens
        speechTokens = []
        Task { for t in old { await t.cancel() } }
        if ears == .glasses { ears = .none }
    }

    private func addInputs(_ session: DeviceSession) {
        guard inputs == nil else { return }
        do {
            guard let i = try session.addInputs(configuration: InputsConfiguration(consumeBack: true)) else {
                buttons = "not offered by the glasses"
                return
            }
            inputs = i
            setButtons(i.state)
            inputTokens.append(i.statePublisher.listen { [weak self] state in
                Task { @MainActor in self?.inputsStateChanged(state) }
            })
            inputTokens.append(i.errorPublisher.listen { [weak self] error in
                Task { @MainActor in self?.inputsFailed(error) }
            })
            inputsTask = Task { [weak self] in
                for await event in i.events { self?.forward(event) }
            }
        } catch DeviceSessionError.capabilityAlreadyActive {
            // Still attached from before; drop and add again on the next arm.
            try? session.removeInputs()
            buttons = "re-arming"
        } catch {
            buttons = "unavailable"
            problem = "Glasses buttons: \(error.localizedDescription). They may need turning on in the Wearables Developer Center."
            blog("controls", problem ?? "")
        }
    }

    private func setButtons(_ state: InputsState) {
        buttons = String(describing: state)
        buttonsActive = (state == .active)
        if buttonsActive { everActive = true }
    }

    private func inputsStateChanged(_ state: InputsState) {
        let wasActive = buttonsActive
        setButtons(state)
        onCapabilities?()
        if wasActive && state == .inactive {
            // Usually the glasses came off. Re-add when they're back on, or retry shortly.
            blog("controls", "buttons went inactive")
            if glasses?.worn != false { scheduleInputsRearm() }
        }
    }

    private func inputsFailed(_ error: InputsError) {
        problem = "Glasses buttons: \(error.localizedDescription)"
        blog("controls", "inputs error: \(error)")
        switch error {
        case .deviceDisconnected, .connectionClosed:
            sessionEnded()
        case .activationTimeout, .activationFailed, .communicationError:
            scheduleInputsRearm()
        default:
            break
        }
    }

    private func scheduleInputsRearm() {
        rearmTask?.cancel()
        let delay = rearmBackoff.next()
        rearmTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
            guard !Task.isCancelled, let self else { return }
            self.glassesPutOn()
        }
    }

    private func addSpeech(_ session: DeviceSession) async {
        if glassesSpeech == nil {
            var allowed = await glasses?.permission(.microphone) == .granted
            if !allowed, UIApplication.shared.applicationState == .active {
                // Asking opens Meta AI, so only while the person is looking at the app.
                allowed = await glasses?.ensurePermission(.microphone) ?? false
            }
            if allowed {
                do {
                    if let sp = try session.addSpeech() {
                        glassesSpeech = sp
                        ears = .glasses
                        speechTokens.append(sp.transcriptionPublisher.listen { [weak self] r in
                            Task { @MainActor in self?.heardText(r.text, final: r.isFinal, source: "glasses") }
                        })
                        speechTokens.append(sp.errorPublisher.listen { [weak self] error in
                            Task { @MainActor in self?.glassesSpeechFailed(error) }
                        })
                        speechTokens.append(sp.statePublisher.listen { [weak self] state in
                            Task { @MainActor in self?.glassesSpeechState(state) }
                        })
                    }
                } catch DeviceSessionError.capabilityAlreadyActive {
                    try? session.removeSpeech()
                } catch {
                    problem = "Glasses speech: \(error.localizedDescription). Using the iPhone's recognizer."
                    blog("controls", problem ?? "")
                }
            }
        }
        if glassesSpeech == nil { ears = await phoneSpeechAllowed(ask: false) ? .phone : .none }
    }

    private func startInvocations() {
        guard invocations == nil, let device = glasses?.activeDevice else { return }
        do {
            let stream = try VoiceInvocationsStream(wearables: Wearables.shared)
            invocationTokens.append(stream.invocationsPublisher.listen { [weak self] invocation in
                Task { @MainActor in self?.invoked(invocation) }
            })
            invocationTokens.append(stream.errorPublisher.listen { [weak self] error in
                Task { @MainActor in
                    self?.heyMeta = "unavailable"
                    blog("controls", "Hey Meta: \(error)")
                }
            })
            try stream.start(deviceIdentifier: device)
            invocations = stream
            heyMeta = "on"
        } catch {
            heyMeta = "unavailable"
        }
    }

    private func invoked(_ invocation: any VoiceInvocation) {
        // Every invocation must be answered, or Meta AI reports a failure.
        if let launch = invocation as? LaunchApp {
            Task { _ = await launch.responseHandle.sendSuccess(actionOutput: nil) }
        }
        onInvoked?()
    }

    private nonisolated func describe(_ event: InputEvent) -> ([String: JSONValue], String)? {
        switch event {
        case let .capture(press, _, _):
            let name: String
            switch press {
            case .shortPress: name = "shortPress"
            case .hold: name = "hold"
            case .doublePress: name = "doublePress"
            }
            return (["kind": "capture", "press": .string(name)], "capture button: \(name)")
        case .select:
            return (["kind": "select"], "double tap")
        case .back:
            return (["kind": "back"], "back")
        case let .nav(direction, _, _):
            let d: String
            switch direction {
            case .up: d = "up"
            case .down: d = "down"
            case .left: d = "left"
            case .right: d = "right"
            }
            return (["kind": "nav", "direction": .string(d)], "swipe \(d)")
        case .button:
            return (["kind": "button"], "action button")
        case .drag:
            return nil
        @unknown default:
            return nil
        }
    }

    private func forward(_ event: InputEvent) {
        guard let (payload, words) = describe(event) else { return }
        blog("controls", "input: \(words)")
        onInput?(payload, words)
    }

    // MARK: Listening

    /// off: nothing listens (saves battery, music keeps playing).
    /// command / dictation: every partial and final goes to the conductor; it
    /// decides when you're done.
    func setListening(_ mode: String) {
        let was = listenMode
        listenMode = mode
        heardSinceListen = false
        let recognizerState = glassesSpeech.map { String(describing: $0.state) } ?? "none"
        let fallback = phoneOverride ? ", iPhone fallback" : ""
        blog("speech", "listen \(mode) (was \(was)); ears \(ears.rawValue)\(fallback), glasses speech \(recognizerState)")
        if mode != "dictation", phoneOverride {
            phoneOverride = false
            stopPhoneRecognizer()
            blog("speech", "back to the glasses recognizer")
        }
        applyListening()
        dictationWatch?.cancel()
        dictationWatch = nil
        if mode == "dictation", was != "dictation" {
            // After photos the glasses recognizer can go quiet. Start it fresh, then make sure words arrive.
            if let sp = glassesSpeech, !phoneOverride {
                blog("speech", "fresh glasses recognizer for dictation")
                sp.stop()
                Task { [weak self] in
                    try? await Task.sleep(nanoseconds: 300_000_000)
                    guard let self, self.listenMode == "dictation", !self.phoneOverride, let sp = self.glassesSpeech else { return }
                    sp.start()
                    self.markListenStart()
                }
            }
            watchDictation()
        }
    }

    /// No words from the glasses within 6 s of the prompt ending: listen with the iPhone recognizer instead.
    private func watchDictation() {
        guard glassesSpeech != nil else { return }
        dictationWatch = Task { [weak self] in
            var quietFor = 0.0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 500_000_000)
                guard let self, !Task.isCancelled, self.listenMode == "dictation", !self.phoneOverride else { return }
                if self.heardSinceListen { return }
                quietFor = (self.speaking || Date() < self.quietUntil) ? 0 : quietFor + 0.5
                if quietFor >= 6 {
                    guard await self.phoneSpeechAllowed(ask: false) else {
                        blog("speech", "no words from the glasses in 6 s; iPhone recognizer not allowed")
                        return
                    }
                    guard self.listenMode == "dictation", !self.heardSinceListen else { return }
                    blog("speech", "no words from the glasses in 6 s; switching dictation to the iPhone recognizer")
                    self.phoneOverride = true
                    self.glassesSpeech?.stop()
                    self.startPhoneRecognizer()
                    return
                }
            }
        }
    }

    private var wantsToListen: Bool { listenMode == "command" || listenMode == "dictation" }

    private func applyListening() {
        keepAliveTask?.cancel()
        keepAliveTask = nil
        if let sp = glassesSpeech, !phoneOverride {
            stopPhoneRecognizer()
            if wantsToListen {
                if sp.state != .started && sp.state != .starting { sp.start() }
                markListenStart()
                startKeepAlive()
            } else {
                sp.stop()
            }
            if !speaking { useAudio(listening: false) }
            return
        }
        if wantsToListen, ears == .phone || phoneOverride {
            if speaking { resumePhoneAfterSpeech = true; return }
            startPhoneRecognizer()
            startKeepAlive()
        } else {
            stopPhoneRecognizer()
            useAudio(listening: false)
        }
    }

    private func markListenStart() {
        listenStartedAt = Date()
        lastWordsAt = nil
    }

    private func startKeepAlive() {
        keepAliveTask?.cancel()
        keepAliveTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                guard let self, !Task.isCancelled, self.wantsToListen, let started = self.listenStartedAt else { continue }
                if self.keepAlive.decide(startedAt: started, lastWordsAt: self.lastWordsAt, now: Date()) == .restart {
                    self.restartListening("keep-alive")
                }
            }
        }
    }

    private func restartListening(_ why: String) {
        guard wantsToListen, Date().timeIntervalSince(lastRestart) > 1 else { return }
        lastRestart = Date()
        blog("controls", "restarting speech (\(why))")
        if let sp = glassesSpeech, !phoneOverride {
            sp.stop()
            Task { [weak self] in
                try? await Task.sleep(nanoseconds: 300_000_000)
                guard let self, self.wantsToListen, !self.phoneOverride, let sp = self.glassesSpeech else { return }
                sp.start()
                self.markListenStart()
            }
        } else if ears == .phone || phoneOverride, !speaking {
            restartPhoneRecognizer()
        }
    }

    private func glassesSpeechState(_ state: SpeechState) {
        blog("speech", "glasses recognizer \(state)")
        guard !phoneOverride else { return }
        // Stopped while we were talking: start again once the line is done.
        if state == .stopped, wantsToListen, speaking { restartAfterSpeaking = true }
        // The glasses stop listening on their own after about a minute. Start again.
        if state == .stopped, wantsToListen, !speaking {
            Task { [weak self] in
                try? await Task.sleep(nanoseconds: 300_000_000)
                guard let self, self.wantsToListen, !self.phoneOverride, let sp = self.glassesSpeech, sp.state == .stopped else { return }
                blog("controls", "glasses speech stopped by itself; starting it again")
                sp.start()
                self.markListenStart()
            }
        }
    }

    private func glassesSpeechFailed(_ error: SpeechError) {
        blog("controls", "glasses speech error: \(error)")
        if error == .alreadyListening { return }
        problem = "Glasses speech: \(error.localizedDescription). Switched to the iPhone's recognizer."
        dropSpeech()
        Task {
            ears = await phoneSpeechAllowed(ask: false) ? .phone : .none
            onCapabilities?()
            applyListening()
        }
    }

    private func heardText(_ text: String, final: Bool, source: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty, wantsToListen else { return }
        if phoneOverride, source == "glasses" { return }
        // Don't send our own voice back: skip while speaking and just after. Glasses words arrive late.
        let quietEnd = source == "glasses" ? quietUntil.addingTimeInterval(1.1) : quietUntil
        if speaking || Date() < quietEnd {
            if final { blog("speech", "dropped while speaking (\(source)): \(String(t.prefix(40)))") }
            return
        }
        if Date().timeIntervalSince(lastSaidAt) < 12, Self.looksLikeEcho(t, of: lastSaid) {
            blog("speech", "dropped our own voice (\(source)): \(String(t.prefix(40)))")
            return
        }
        if !heardSinceListen { blog("speech", "first words (\(source), \(final ? "final" : "partial")): \(String(t.prefix(40)))") }
        heardSinceListen = true
        if final { blog("speech", "heard (\(source)): \(String(t.prefix(40)))") }
        lastWordsAt = Date()
        lastHeard = t
        onSpeech?(t, final, source)
        if final { seq += 1 }
    }

    var speechSeq: Int { seq }

    /// Most of the heard words were in what we just said: our own voice through the glasses mic.
    static func looksLikeEcho(_ heard: String, of said: String) -> Bool {
        func words(_ s: String) -> [String] {
            s.lowercased().split { !($0.isLetter || $0.isNumber || $0 == "'") }.map(String.init)
        }
        let h = words(heard)
        let saidWords = Set(words(said))
        guard h.count >= 5, !saidWords.isEmpty else { return false }   // short commands often repeat the menu
        return Double(h.filter { saidWords.contains($0) }.count) / Double(h.count) >= 0.6
    }

    // MARK: Phone recognizer

    /// Speech recognition and the microphone on the iPhone. Asks only when `ask`.
    func phoneSpeechAllowed(ask: Bool) async -> Bool {
        var speech = SFSpeechRecognizer.authorizationStatus()
        if speech == .notDetermined && ask {
            speech = await withCheckedContinuation { c in SFSpeechRecognizer.requestAuthorization { c.resume(returning: $0) } }
        }
        var mic = AVAudioApplication.shared.recordPermission == .granted
        if AVAudioApplication.shared.recordPermission == .undetermined && ask {
            mic = await AVAudioApplication.requestRecordPermission()
        }
        return speech == .authorized && mic && (recognizer?.isAvailable ?? false)
    }

    func phoneSpeechPermission() -> PermissionState {
        let speech = SFSpeechRecognizer.authorizationStatus()
        let mic = AVAudioApplication.shared.recordPermission
        if speech == .authorized && mic == .granted { return .granted }
        if speech == .denied || speech == .restricted || mic == .denied { return .denied }
        return .notAsked
    }

    func refreshEars() async {
        if glassesSpeech == nil {
            ears = await phoneSpeechAllowed(ask: false) ? .phone : .none
            onCapabilities?()
        }
    }

    private func startPhoneRecognizer() {
        guard recognition == nil, let recognizer else { return }
        useAudio(listening: true)
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        if recognizer.supportsOnDeviceRecognition { req.requiresOnDeviceRecognition = true }
        req.taskHint = .dictation
        request = req
        phoneText = ""

        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0 else {
            problem = "The iPhone microphone isn't available right now."
            return
        }
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            req.append(buffer)
        }
        engine.prepare()
        do { try engine.start() } catch {
            problem = "iPhone microphone: \(error.localizedDescription)"
            stopPhoneRecognizer()
            return
        }
        markListenStart()
        recognitionGen += 1
        let gen = recognitionGen
        recognition = recognizer.recognitionTask(with: req) { [weak self] result, error in
            let text = result?.bestTranscription.formattedString
            let isFinal = result?.isFinal ?? false
            let failed = error != nil
            Task { @MainActor in
                // A cancelled task still calls back once; ignore all but the current one.
                guard let self, gen == self.recognitionGen else { return }
                self.phoneResult(text, isFinal: isFinal, failed: failed)
            }
        }
    }

    private func phoneResult(_ text: String?, isFinal: Bool, failed: Bool) {
        if let text, !text.isEmpty, text != phoneText {
            phoneText = text
            heardText(text, final: isFinal, source: "phone")
            // The phone recognizer rarely says "final" by itself. A short pause ends
            // the utterance here; the conductor still decides when you're done.
            endpointTask?.cancel()
            if !isFinal {
                endpointTask = Task { [weak self] in
                    try? await Task.sleep(nanoseconds: 1_300_000_000)
                    guard !Task.isCancelled, let self else { return }
                    self.heardText(self.phoneText, final: true, source: "phone")
                    self.restartPhoneRecognizer()
                }
            }
        }
        if isFinal || failed {
            endpointTask?.cancel()
            restartPhoneRecognizer()
        }
    }

    private func restartPhoneRecognizer() {
        stopPhoneRecognizer()
        if wantsToListen, glassesSpeech == nil && ears == .phone || phoneOverride, !speaking {
            startPhoneRecognizer()
        }
    }

    private func stopPhoneRecognizer() {
        recognitionGen += 1
        endpointTask?.cancel()
        endpointTask = nil
        if engine.isRunning { engine.stop() }
        engine.inputNode.removeTap(onBus: 0)
        request?.endAudio()
        recognition?.cancel()
        request = nil
        recognition = nil
        phoneText = ""
    }

    // MARK: Audio session

    /// Listening on the iPhone's recognizer needs the Bluetooth call profile
    /// (HFP). It's lower quality, uses more glasses battery, and on some
    /// iPhones (iOS 26, iPhone 17) speech over HFP can be silent, so it's on
    /// only while the phone listens. Spoken lines always play over the normal
    /// media profile: listening pauses while the app speaks.
    private func useAudio(listening: Bool) {
        let s = AVAudioSession.sharedInstance()
        audioListening = listening
        do {
            if listening {
                var opts: AVAudioSession.CategoryOptions = [.duckOthers]
                if #available(iOS 26.0, *) {
                    opts.insert(.allowBluetoothHFP)
                } else {
                    opts.insert(AVAudioSession.CategoryOptions(rawValue: 0x4)) // allowBluetooth
                }
                try s.setCategory(.playAndRecord, mode: .voiceChat, options: opts)
                try s.setActive(true)
            } else {
                try s.setCategory(.playback, mode: .spokenAudio, options: [.duckOthers])
                releaseAudioSoon()
            }
        } catch {
            problem = "Audio: \(error.localizedDescription)"
        }
    }

    private func holdAudio() {
        releaseTask?.cancel()
        try? AVAudioSession.sharedInstance().setActive(true)
    }

    /// Lets music come back up once nothing is speaking or listening.
    private func releaseAudioSoon() {
        releaseTask?.cancel()
        releaseTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 1_500_000_000)
            guard !Task.isCancelled, let self, !self.speaking, !self.audioListening else { return }
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        }
    }

    // MARK: Speaking

    func say(_ text: String, interrupt: Bool = true) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        if interrupt, synth.isSpeaking { synth.stopSpeaking(at: .immediate) }
        if audioListening {
            // Never speak over HFP: pause the phone recognizer and switch to media audio.
            stopPhoneRecognizer()
            resumePhoneAfterSpeech = true
        }
        // Always ensure media playback audio before TTS (e.g. after Gemini Live HFP).
        useAudio(listening: false)
        lastSaid = t
        lastSaidAt = Date()
        let u = AVSpeechUtterance(string: t)
        u.rate = VoiceSettings.rate
        u.voice = VoiceSettings.voice
        speaking = true
        speechGen += 1
        let gen = speechGen
        holdAudio()
        synth.speak(u)
        speakWatchdog?.cancel()
        let maxSeconds = min(20.0, max(5.0, Double(t.count) * 0.08 + 3.0))
        speakWatchdog = Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(maxSeconds * 1_000_000_000))
            guard !Task.isCancelled, let self, self.speechGen == gen, self.speaking else { return }
            blog("speech", "TTS watchdog cleared wedged speaking state after \(String(format: "%.1f", maxSeconds))s")
            self.speaking = false
            self.quietUntil = Date().addingTimeInterval(0.2)
            if !self.audioListening { self.releaseAudioSoon() }
        }
    }

    func stopSpeaking() {
        speakWatchdog?.cancel()
        speakWatchdog = nil
        speechGen += 1
        if synth.isSpeaking { synth.stopSpeaking(at: .immediate) }
        speaking = false
    }

    fileprivate func finishedSpeaking() {
        guard !synth.isSpeaking else { return }
        speakWatchdog?.cancel()
        speaking = false
        quietUntil = Date().addingTimeInterval(0.4)
        if restartAfterSpeaking {
            restartAfterSpeaking = false
            if wantsToListen, !phoneOverride, let sp = glassesSpeech, sp.state == .stopped {
                blog("speech", "glasses recognizer stopped during our line; starting it again")
                sp.start()
                markListenStart()
            }
        }
        if resumePhoneAfterSpeech {
            resumePhoneAfterSpeech = false
            if wantsToListen, glassesSpeech == nil && ears == .phone || phoneOverride {
                Task { [weak self] in
                    try? await Task.sleep(nanoseconds: 400_000_000)
                    guard let self, !self.speaking else { return }
                    self.startPhoneRecognizer()
                }
                return
            }
        }
        if !audioListening { releaseAudioSoon() }
    }

    // MARK: Tones

    func chime(_ name: String) {
        if chimes[name] == nil, let data = Tones.wav(for: name) {
            chimes[name] = try? AVAudioPlayer(data: data)
        }
        guard let p = chimes[name] else { return }
        holdAudio()
        p.currentTime = 0
        p.play()
        if !audioListening, !speaking { releaseAudioSoon() }
    }
}

extension VoiceController: AVSpeechSynthesizerDelegate {
    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        Task { @MainActor in self.finishedSpeaking() }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        Task { @MainActor in self.finishedSpeaking() }
    }
}

/// The spoken voice and speed, from Settings.
enum VoiceSettings {
    static let voiceKey = "voiceIdentifier"
    static let rateKey = "voiceRate"

    static var rate: Float {
        let r = UserDefaults.standard.object(forKey: rateKey) as? Double ?? 0.52
        return Float(min(max(r, 0.3), 0.65))
    }

    static var voice: AVSpeechSynthesisVoice? {
        if let id = UserDefaults.standard.string(forKey: voiceKey), let v = AVSpeechSynthesisVoice(identifier: id) {
            return v
        }
        return defaultVoice
    }

    static let defaultVoice: AVSpeechSynthesisVoice? = {
        let en = AVSpeechSynthesisVoice.speechVoices().filter { $0.language == "en-US" }
        return en.first { $0.quality == .premium } ?? en.first { $0.quality == .enhanced }
            ?? AVSpeechSynthesisVoice(language: "en-US")
    }()

    static var choices: [AVSpeechSynthesisVoice] {
        AVSpeechSynthesisVoice.speechVoices()
            .filter { $0.language.hasPrefix("en") }
            .sorted { ($0.quality.rawValue, $0.name) > ($1.quality.rawValue, $1.name) }
    }
}

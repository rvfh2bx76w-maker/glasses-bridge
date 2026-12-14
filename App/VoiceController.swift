import Foundation
import AVFoundation
import Speech
import UIKit
import UserNotifications
import MWDATCore
import MWDATInputs
import MWDATSpeech

/// The glasses controls on the phone side.
///
/// The phone is only ears, mouth and buttons. Every decision (what a press means,
/// when a capture or a description is over, what to say back) is made by the
/// conductor on EVO-X1 (server/flow.py), so the rules can change without a new
/// build. This class:
///   - sends glasses button and touchpad events (DAT Inputs) as `input`,
///   - sends what you say as `speech` (DAT Speech on the glasses, or the phone's
///     own recognizer on the Bluetooth mic when that is not available),
///   - turns "Hey Meta, start Glasses Bridge" (Voice Invocations) into `cmd wake`,
///   - speaks `say` through the glasses speakers, plays `chime` tones,
///   - takes photos on `capture`, starts and stops the camera on `stream`,
///   - posts an iPhone notification on `notify` when the app is not in front.
@MainActor
final class VoiceController: NSObject, ObservableObject {
    // What the screen shows.
    @Published var link = "off"
    @Published var phase = "idle"
    @Published var moduleTitle: String?
    @Published var photos = 0
    @Published var minPhotos = 0
    @Published var maxPhotos = 0
    @Published var transcript = ""
    @Published var heard = ""
    @Published var lastSaid = ""
    @Published var question: String?
    @Published var options: [String] = []
    @Published var hint = ""
    @Published var parked = false
    @Published var buttons = "off"          // glasses buttons (DAT Inputs)
    @Published var ears = "none"            // "glasses", "phone" or "none"
    @Published var listenMode = "off"
    @Published var heyMeta = "off"          // Voice Invocations
    @Published var problem: String?

    private let socket = ControlSocket()
    private weak var glasses: GlassesModel?
    private let synth = AVSpeechSynthesizer()
    private var url: URL?
    private var token = ""
    private var reconnectTask: Task<Void, Never>?
    private var streamStartedHere = false

    // Glasses (DAT) pieces.
    private var inputs: Inputs?
    private var inputsTask: Task<Void, Never>?
    private var inputTokens: [any AnyListenerToken] = []
    private var glassesSpeech: Speech?
    private var speechTokens: [any AnyListenerToken] = []
    private var invocations: VoiceInvocationsStream?
    private var invocationTokens: [any AnyListenerToken] = []

    // Phone recognizer, used when DAT Speech is not available.
    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
    private let engine = AVAudioEngine()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var recognition: SFSpeechRecognitionTask?
    private var phoneText = ""
    private var recognitionGen = 0
    private var endpointTask: Task<Void, Never>?

    // One number per utterance so the conductor can drop a repeat of the same one.
    private var seq = 0
    private var speaking = false
    private var quietUntil = Date.distantPast

    private var chimes: [String: AVAudioPlayer] = [:]

    func attach(_ glasses: GlassesModel) {
        guard self.glasses == nil else { return }
        self.glasses = glasses
        synth.delegate = self
        glasses.onPhoto = { [weak self] data in self?.photoTaken(data) }
        socket.onState = { [weak self] state in Task { @MainActor in self?.linkChanged(state) } }
        socket.onMessage = { [weak self] type, payload in
            Task { @MainActor in self?.handle(type: type, payload: payload) }
        }
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
        useAudio(listening: false)
    }

    // MARK: Link to the conductor

    func connect(url: String, token: String) {
        guard let u = URL(string: url) else { return }
        self.url = u
        self.token = token
        reconnectTask?.cancel()
        socket.connect(url: u, token: token, hello: hello())
        Task { await armGlasses() }
    }

    func disconnect() {
        url = nil
        reconnectTask?.cancel()
        setListening("off")
        socket.disconnect()
    }

    func appBecameActive() {
        if let u = url, link != "connected", link != "connecting" {
            socket.connect(url: u, token: token, hello: hello())
        }
        if url != nil, buttons != "active" { Task { await armGlasses() } }
    }

    private func hello() -> [String: Any] {
        [
            "app": "glasses-bridge-ios",
            "version": Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "?",
            "capabilities": [
                "inputs": buttons == "active",
                "speech": ears,
                "voice_invocation": heyMeta == "on",
                "tts": true,
            ] as [String: Any],
        ]
    }

    private func linkChanged(_ state: String) {
        link = state
        guard state == "dropped" || state == "failed", url != nil else { return }
        reconnectTask?.cancel()
        reconnectTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            guard !Task.isCancelled, let self, let u = self.url else { return }
            self.link = "reconnecting"
            self.socket.connect(url: u, token: self.token, hello: self.hello())
        }
    }

    // MARK: Commands from the screen, Shortcuts and the Action Button

    func command(_ name: String, arg: String? = nil) {
        var p: [String: Any] = ["name": name]
        if let arg { p["arg"] = arg }
        socket.send(type: "cmd", payload: p)
    }

    /// glassesbridge://wake, glassesbridge://module/list-it, glassesbridge://cmd/done
    /// (for an iOS Shortcut on the Action Button or Back Tap).
    func handle(url: URL) -> Bool {
        guard url.scheme == "glassesbridge" else { return false }
        let parts = url.pathComponents.filter { $0 != "/" }
        switch url.host {
        case "wake": command("wake")
        case "module": if let m = parts.first { command("module", arg: m) } else { command("wake") }
        case "cmd": if let c = parts.first { command(c) } else { return false }
        default: return false
        }
        return true
    }

    // MARK: Messages from the conductor

    private func handle(type: String, payload p: [String: Any]) {
        switch type {
        case "say":
            say(p["text"] as? String ?? "", interrupt: p["interrupt"] as? Bool ?? true)
        case "chime":
            chime(p["name"] as? String ?? "ok")
        case "listen":
            setListening(p["mode"] as? String ?? "off")
        case "capture":
            if (p["action"] as? String) == "photo" {
                Task { await glasses?.capturePhotoStartingStream() }
            }
        case "stream":
            let on = p["on"] as? Bool ?? false
            Task { await self.setStream(on) }
        case "state":
            phase = p["phase"] as? String ?? phase
            moduleTitle = p["module_title"] as? String
            photos = p["photos"] as? Int ?? 0
            minPhotos = p["min_photos"] as? Int ?? 0
            maxPhotos = p["max_photos"] as? Int ?? 0
            transcript = p["transcript"] as? String ?? ""
            question = p["question"] as? String
            options = p["options"] as? [String] ?? []
            hint = p["hint"] as? String ?? ""
            parked = p["parked"] as? Bool ?? false
        case "notify":
            notify(title: p["title"] as? String ?? "Glasses Bridge", body: p["body"] as? String ?? "",
                   onlyIfBackground: p["only_if_background"] as? Bool ?? true)
        default:
            break
        }
    }

    private func setStream(_ on: Bool) async {
        guard let g = glasses else { return }
        if on, !g.streamRunning {
            await g.startStream()
            streamStartedHere = g.streamRunning
        } else if !on, streamStartedHere {
            g.stopStream()
            streamStartedHere = false
        }
    }

    private func photoTaken(_ jpeg: Data) {
        // Photos only matter to the conductor while a capture is open.
        guard phase == "capture" || phase == "choose" else { return }
        socket.sendPhoto(jpeg)
    }

    // MARK: Glasses buttons, glasses speech, "Hey Meta"

    /// Adds Inputs and Speech to the glasses session and starts Voice Invocations.
    /// Each is optional: whatever fails, the phone fallbacks keep the flow working.
    func armGlasses() async {
        guard let g = glasses else { return }
        let session: DeviceSession
        do { session = try await g.controlSession() } catch {
            buttons = "no glasses"
            problem = "Glasses controls: \(error.localizedDescription)"
            sendCapabilities()
            return
        }

        if inputs == nil {
            do {
                if let i = try session.addInputs(configuration: InputsConfiguration(consumeBack: true)) {
                    inputs = i
                    buttons = String(describing: i.state)
                    inputTokens.append(i.statePublisher.listen { [weak self] state in
                        Task { @MainActor in
                            self?.buttons = String(describing: state)
                            self?.sendCapabilities()
                        }
                    })
                    inputTokens.append(i.errorPublisher.listen { [weak self] error in
                        Task { @MainActor in self?.problem = "Glasses buttons: \(error)" }
                    })
                    inputsTask = Task { [weak self] in
                        for await event in i.events { self?.forward(event) }
                    }
                } else {
                    buttons = "not offered"
                }
            } catch {
                buttons = "unavailable"
                problem = "Glasses buttons: \(error). They may need enabling in the Wearables Developer Center."
            }
        }

        if glassesSpeech == nil {
            do {
                var status = try await Wearables.shared.checkPermissionStatus(.microphone)
                if status != .granted {
                    status = try await Wearables.shared.requestPermission(.microphone)
                }
                if status == .granted, let sp = try session.addSpeech() {
                    glassesSpeech = sp
                    ears = "glasses"
                    speechTokens.append(sp.transcriptionPublisher.listen { [weak self] r in
                        Task { @MainActor in self?.heardText(r.text, final: r.isFinal, source: "glasses") }
                    })
                    speechTokens.append(sp.errorPublisher.listen { [weak self] error in
                        Task { @MainActor in self?.glassesSpeechFailed("\(error)") }
                    })
                }
            } catch {
                problem = "Glasses speech: \(error). Using the phone's recognizer."
            }
        }
        if glassesSpeech == nil { ears = await phoneSpeechAllowed() ? "phone" : "none" }

        if invocations == nil, let device = g.activeDevice {
            do {
                let stream = try VoiceInvocationsStream(wearables: Wearables.shared)
                invocationTokens.append(stream.invocationsPublisher.listen { [weak self] invocation in
                    Task { @MainActor in self?.invoked(invocation) }
                })
                invocationTokens.append(stream.errorPublisher.listen { [weak self] error in
                    Task { @MainActor in
                        self?.heyMeta = "error"
                        self?.problem = "Hey Meta launch: \(error)"
                    }
                })
                try stream.start(deviceIdentifier: device)
                invocations = stream
                heyMeta = "on"
            } catch {
                heyMeta = "unavailable"
            }
        }
        sendCapabilities()
        setListening(listenMode)
    }

    private func sendCapabilities() {
        socket.send(type: "hello", payload: hello())
    }

    private func glassesSpeechFailed(_ why: String) {
        problem = "Glasses speech: \(why). Switched to the phone's recognizer."
        glassesSpeech?.stop()
        glassesSpeech = nil
        Task {
            ears = await phoneSpeechAllowed() ? "phone" : "none"
            sendCapabilities()
            setListening(listenMode)
        }
    }

    private func invoked(_ invocation: any VoiceInvocation) {
        // Every invocation must be answered, or Meta AI reports a failure.
        if let launch = invocation as? LaunchApp {
            Task { _ = await launch.responseHandle.sendSuccess(actionOutput: nil) }
        }
        command("wake")
    }

    private nonisolated func describe(_ event: InputEvent) -> [String: Any]? {
        switch event {
        case let .capture(press, _, _):
            let name: String
            switch press {
            case .shortPress: name = "shortPress"
            case .hold: name = "hold"
            case .doublePress: name = "doublePress"
            }
            return ["kind": "capture", "press": name]
        case .select:
            return ["kind": "select"]
        case .back:
            return ["kind": "back"]
        case let .nav(direction, _, _):
            let d: String
            switch direction {
            case .up: d = "up"
            case .down: d = "down"
            case .left: d = "left"
            case .right: d = "right"
            }
            return ["kind": "nav", "direction": d]
        case .button:
            return ["kind": "button"]
        case .drag:
            return nil
        @unknown default:
            return nil
        }
    }

    private func forward(_ event: InputEvent) {
        guard let p = describe(event) else { return }
        heard = "button: " + ((p["press"] as? String) ?? (p["direction"] as? String) ?? (p["kind"] as? String ?? ""))
        socket.send(type: "input", payload: p)
    }

    // MARK: Listening

    /// off: nothing is listening (saves the glasses battery, music keeps playing).
    /// command / dictation: every partial and final result goes to the conductor;
    /// it decides when you are done.
    private func setListening(_ mode: String) {
        listenMode = mode
        let on = (mode == "command" || mode == "dictation")
        if let sp = glassesSpeech {
            if on { sp.start() } else { sp.stop() }
            stopPhoneRecognizer()
            useAudio(listening: false)
            return
        }
        if on, ears == "phone" {
            startPhoneRecognizer()
        } else {
            stopPhoneRecognizer()
            useAudio(listening: false)
        }
    }

    private func heardText(_ text: String, final: Bool, source: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty, listenMode != "off" else { return }
        // Don't send our own voice back: skip while speaking and just after.
        if speaking || Date() < quietUntil { return }
        heard = t
        socket.send(type: "speech", payload: ["text": t, "final": final, "seq": seq, "source": source])
        if final { seq += 1 }
    }

    private func phoneSpeechAllowed() async -> Bool {
        let speechOK: Bool = await withCheckedContinuation { c in
            SFSpeechRecognizer.requestAuthorization { c.resume(returning: $0 == .authorized) }
        }
        let micOK = await AVAudioApplication.requestRecordPermission()
        return speechOK && micOK && (recognizer?.isAvailable ?? false)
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
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            req.append(buffer)
        }
        engine.prepare()
        do { try engine.start() } catch {
            problem = "Phone microphone: \(error.localizedDescription)"
            stopPhoneRecognizer()
            return
        }
        recognitionGen += 1
        let gen = recognitionGen
        recognition = recognizer.recognitionTask(with: req) { [weak self] result, error in
            let text = result?.bestTranscription.formattedString
            let isFinal = result?.isFinal ?? false
            let failed = error != nil
            Task { @MainActor in
                // A cancelled task still calls back once; ignore anything but the current one.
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
            // the utterance here; the conductor still decides when you are done.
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
        stopPhoneRecognizer(keepAudio: true)
        if listenMode == "command" || listenMode == "dictation", glassesSpeech == nil {
            startPhoneRecognizer()
        }
    }

    private func stopPhoneRecognizer(keepAudio: Bool = false) {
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

    /// Listening on the phone's recognizer needs the Bluetooth call profile (HFP).
    /// It is lower quality and uses more glasses battery, so it is on only while
    /// listening; otherwise speech plays over the normal media profile.
    private func useAudio(listening: Bool) {
        let s = AVAudioSession.sharedInstance()
        audioListening = listening
        do {
            if listening {
                var opts: AVAudioSession.CategoryOptions = [.duckOthers]
                if #available(iOS 26.0, *) { opts.insert(.allowBluetoothHFP) } else { opts.insert(.allowBluetooth) }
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

    private var audioListening = false
    private var releaseTask: Task<Void, Never>?

    /// Turns the audio session on for a spoken line or a tone.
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
        guard !text.isEmpty else { return }
        if interrupt, synth.isSpeaking { synth.stopSpeaking(at: .immediate) }
        lastSaid = text
        let u = AVSpeechUtterance(string: text)
        u.rate = 0.52
        u.voice = Self.voice
        speaking = true
        holdAudio()
        synth.speak(u)
    }

    private static let voice: AVSpeechSynthesisVoice? = {
        let en = AVSpeechSynthesisVoice.speechVoices().filter { $0.language == "en-US" }
        return en.first { $0.quality == .premium } ?? en.first { $0.quality == .enhanced }
            ?? AVSpeechSynthesisVoice(language: "en-US")
    }()

    fileprivate func finishedSpeaking() {
        if !synth.isSpeaking {
            speaking = false
            quietUntil = Date().addingTimeInterval(0.4)
            if !audioListening { releaseAudioSoon() }
        }
    }

    // MARK: Tones

    private func chime(_ name: String) {
        if chimes[name] == nil, let data = Tones.wav(for: name) {
            chimes[name] = try? AVAudioPlayer(data: data)
        }
        guard let p = chimes[name] else { return }
        holdAudio()
        p.currentTime = 0
        p.play()
        if !audioListening, !speaking { releaseAudioSoon() }
    }

    // MARK: Notifications

    private func notify(title: String, body: String, onlyIfBackground: Bool) {
        if onlyIfBackground, UIApplication.shared.applicationState == .active { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        let req = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(req)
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

/// Short generated tones, so no sound files ship with the app.
enum Tones {
    /// (frequency Hz, milliseconds) steps; 0 Hz is a gap.
    static let patterns: [String: [(Double, Int)]] = [
        "wake": [(660, 90), (0, 30), (880, 120)],
        "start": [(880, 120)],
        "listen": [(990, 70)],
        "shutter": [(1500, 35), (0, 25), (1100, 35)],
        "done": [(880, 90), (0, 30), (660, 120)],
        "ok": [(740, 70), (0, 50), (740, 70)],
        "attention": [(880, 70), (0, 50), (880, 70), (0, 50), (1175, 140)],
        "error": [(330, 140), (0, 40), (262, 220)],
        "end": [(660, 90), (0, 30), (440, 160)],
        "sleep": [(523, 100), (0, 30), (392, 180)],
    ]

    static func wav(for name: String) -> Data? {
        guard let steps = patterns[name] else { return nil }
        let rate = 22_050
        var samples: [Int16] = []
        for (freq, ms) in steps {
            let n = rate * ms / 1000
            let fade = max(1, min(n / 4, rate / 200))
            for i in 0..<n {
                var v = 0.0
                if freq > 0 {
                    let env = Double(min(i, n - 1 - i, fade)) / Double(fade)
                    v = sin(2 * Double.pi * freq * Double(i) / Double(rate)) * 0.35 * min(env, 1)
                }
                samples.append(Int16(v * Double(Int16.max)))
            }
        }
        var d = Data()
        func put32(_ x: UInt32) { var le = x.littleEndian; d.append(Data(bytes: &le, count: 4)) }
        func put16(_ x: UInt16) { var le = x.littleEndian; d.append(Data(bytes: &le, count: 2)) }
        let bytes = UInt32(samples.count * 2)
        d.append(contentsOf: Array("RIFF".utf8)); put32(36 + bytes)
        d.append(contentsOf: Array("WAVE".utf8))
        d.append(contentsOf: Array("fmt ".utf8)); put32(16); put16(1); put16(1)
        put32(UInt32(rate)); put32(UInt32(rate * 2)); put16(2); put16(16)
        d.append(contentsOf: Array("data".utf8)); put32(bytes)
        samples.withUnsafeBytes { d.append(contentsOf: $0) }
        return d
    }
}

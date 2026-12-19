import Foundation
import AVFoundation
import BridgeCore

/// Full-duplex voice session between the iPhone/Meta glasses and EVO-X1's
/// `wss://<host>/live` Gemini Live proxy.
///
/// Audio routing uses `.playAndRecord` + `.voiceChat` with Bluetooth HFP so
/// Meta glasses mic/speakers work with hardware echo cancellation.
@MainActor
final class GeminiLiveController: NSObject, ObservableObject {
    static let voiceKey = "geminiLiveVoice"
    static let voices = ["Aoede", "Puck", "Charon", "Kore", "Fenrir"]
    static let defaultVoice = "Aoede"

    static var selectedVoice: String {
        let saved = UserDefaults.standard.string(forKey: voiceKey) ?? defaultVoice
        return voices.contains(saved) ? saved : defaultVoice
    }

    enum State: Equatable {
        case off
        case connecting
        case live
        case error(String)

        var isActive: Bool {
            switch self {
            case .connecting, .live: return true
            case .off, .error: return false
            }
        }

        var label: String {
            switch self {
            case .off: return "Off"
            case .connecting: return "Connecting…"
            case .live: return "Live"
            case .error: return "Error"
            }
        }
    }

    @Published private(set) var state: State = .off
    @Published private(set) var userTranscript = ""
    @Published private(set) var modelTranscript = ""
    @Published private(set) var lastToolStatus: String?
    @Published private(set) var activeVoice: String = GeminiLiveController.defaultVoice
    @Published private(set) var isSpeaking = false

    /// Called synchronously before acquiring AVAudioSession so VoiceController can yield.
    var onBeforeStart: (() -> Void)?
    /// Called after releasing AVAudioSession so VoiceController can restore.
    var onAfterStop: (() -> Void)?

    private static let prefixMicPCM: UInt8 = 0x01
    private static let prefixJPEG: UInt8 = 0x02
    private static let prefixSpeakerPCM: UInt8 = 0x03

    private static let inputSampleRate: Double = 16_000
    private static let outputSampleRate: Double = 24_000
    /// ~100 ms of 16 kHz mono Int16 PCM (1600 samples * 2 bytes).
    private static let micChunkBytes = 3_200
    private static let maxTranscriptChars = 2_000

    private var urlSession: URLSession?
    private var socketTask: URLSessionWebSocketTask?
    private var receiveTask: Task<Void, Never>?
    private var sessionGen = 0

    private var audioEngine: AVAudioEngine?
    private var playerNode: AVAudioPlayerNode?
    private var playbackFormat: AVAudioFormat?
    private var pendingBuffers = 0

    private var userTurnEnded = true
    private var modelTurnEnded = true
    private var audioActive = false
    private var receivedFirstPlaybackChunk = false

    // MARK: Public API

    func toggle(url: URL, token: String) {
        if state.isActive {
            stop()
        } else {
            start(url: url, token: token)
        }
    }

    func start(url: URL, token: String) {
        guard !state.isActive else { return }

        sessionGen += 1
        let gen = sessionGen
        let voice = Self.selectedVoice
        activeVoice = voice
        userTranscript = ""
        modelTranscript = ""
        lastToolStatus = nil
        userTurnEnded = true
        modelTurnEnded = true
        isSpeaking = false
        pendingBuffers = 0
        receivedFirstPlaybackChunk = false
        state = .connecting
        blog("live", "starting Gemini Live (\(voice)) -> \(url.absoluteString)")

        // Pause VoiceController before acquiring microphone permissions / audio session.
        onBeforeStart?()

        Task { [weak self] in
            guard let self, gen == self.sessionGen else { return }
            let granted = await self.requestMicPermission()
            guard gen == self.sessionGen else { return }
            guard granted else {
                self.fail("Microphone permission is required for Gemini Live.", gen: gen)
                return
            }

            do {
                try self.configureAudioSession()
            } catch {
                self.fail("Audio session failed: \(error.localizedDescription)", gen: gen)
                return
            }

            var request = URLRequest(url: url)
            request.timeoutInterval = 30
            if !token.isEmpty {
                request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
            }

            let session = URLSession(configuration: .default)
            let task = session.webSocketTask(with: request)
            self.urlSession = session
            self.socketTask = task
            task.resume()

            self.sendJSON(["type": "start", "voice": voice], on: task)

            do {
                try self.startAudioEngine(sendingTo: task)
            } catch {
                self.fail("Audio engine failed: \(error.localizedDescription)", gen: gen)
                return
            }

            self.startReceiveLoop(task: task, gen: gen)
        }
    }

    func stop() {
        let wasActive = state.isActive || socketTask != nil || audioActive
        sessionGen += 1

        if let task = socketTask {
            sendJSON(["type": "stop"], on: task)
            task.cancel(with: .normalClosure, reason: nil)
        }
        cleanupResources()
        state = .off

        if wasActive {
            blog("live", "stopped")
            onAfterStop?()
        }
    }

    func dismissError() {
        if case .error = state {
            state = .off
        }
    }

    func sendText(_ text: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, let task = socketTask, state.isActive else { return }
        sendJSON(["type": "text", "text": trimmed], on: task)
    }

    func sendJPEG(_ jpeg: Data) {
        guard !jpeg.isEmpty, let task = socketTask, state == .live else { return }
        var frame = Data(capacity: 1 + jpeg.count)
        frame.append(Self.prefixJPEG)
        frame.append(jpeg)
        task.send(.data(frame)) { error in
            if let error {
                blog("live", "JPEG send failed: \(error.localizedDescription)")
            }
        }
    }

    // MARK: Permissions & Audio Session

    private func requestMicPermission() async -> Bool {
        switch AVAudioApplication.shared.recordPermission {
        case .granted:
            return true
        case .denied:
            return false
        case .undetermined:
            return await AVAudioApplication.requestRecordPermission()
        @unknown default:
            return false
        }
    }

    private func configureAudioSession() throws {
        let session = AVAudioSession.sharedInstance()
        var opts: AVAudioSession.CategoryOptions = [.defaultToSpeaker]
        if #available(iOS 26.0, *) {
            opts.insert(.allowBluetoothHFP)
        } else {
            opts.insert(AVAudioSession.CategoryOptions(rawValue: 0x4)) // .allowBluetooth
        }
        try session.setCategory(.playAndRecord, mode: .voiceChat, options: opts)
        try session.setActive(true)
        audioActive = true
    }

    private func releaseAudioSession() {
        guard audioActive else { return }
        audioActive = false
        let session = AVAudioSession.sharedInstance()
        try? session.setCategory(.playback, mode: .spokenAudio, options: [.duckOthers])
        try? session.setActive(false, options: .notifyOthersOnDeactivation)
    }

    // MARK: AVAudioEngine (Capture + Playback)

    private func startAudioEngine(sendingTo task: URLSessionWebSocketTask) throws {
        let engine = AVAudioEngine()
        let player = AVAudioPlayerNode()
        guard let playFmt = AVAudioFormat(standardFormatWithSampleRate: Self.outputSampleRate, channels: 1) else {
            throw LiveAudioError.formatUnavailable("playback 24 kHz Float32")
        }
        guard let targetFmt = AVAudioFormat(commonFormat: .pcmFormatInt16,
                                            sampleRate: Self.inputSampleRate,
                                            channels: 1,
                                            interleaved: true) else {
            throw LiveAudioError.formatUnavailable("capture 16 kHz Int16")
        }

        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: playFmt)

        let inputNode = engine.inputNode
        let inputFmt = inputNode.outputFormat(forBus: 0)
        guard inputFmt.sampleRate > 0, inputFmt.channelCount > 0 else {
            throw LiveAudioError.microphoneUnavailable
        }
        guard let converter = AVAudioConverter(from: inputFmt, to: targetFmt) else {
            throw LiveAudioError.formatUnavailable("AVAudioConverter")
        }

        let ratio = Self.inputSampleRate / inputFmt.sampleRate
        let accumulator = MicChunkAccumulator(chunkSize: Self.micChunkBytes, prefix: Self.prefixMicPCM)

        inputNode.removeTap(onBus: 0)
        inputNode.installTap(onBus: 0, bufferSize: 1024, format: inputFmt) { buffer, _ in
            let outCapacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 16
            guard let outBuffer = AVAudioPCMBuffer(pcmFormat: targetFmt, frameCapacity: outCapacity) else {
                return
            }

            var provided = false
            var convError: NSError?
            let status = converter.convert(to: outBuffer, error: &convError) { _, outStatus in
                if provided {
                    outStatus.pointee = .noDataNow
                    return nil
                }
                provided = true
                outStatus.pointee = .haveData
                return buffer
            }

            guard convError == nil,
                  status == .haveData || status == .inputRanDry || status == .endOfStream,
                  outBuffer.frameLength > 0,
                  let int16Ptr = outBuffer.int16ChannelData?[0] else {
                return
            }

            let byteCount = Int(outBuffer.frameLength) * MemoryLayout<Int16>.size
            let rawBytes = Data(bytes: int16Ptr, count: byteCount)
            for frame in accumulator.appendAndDrain(rawBytes) {
                if accumulator.markFirstFrameSent() {
                    blog("live", "first mic PCM frame sent (\(frame.count - 1) B)")
                }
                task.send(.data(frame)) { _ in }
            }
        }

        engine.prepare()
        try engine.start()
        player.play()
        blog("live", "mic capture started (\(Int(inputFmt.sampleRate)) Hz, \(inputFmt.channelCount) ch -> 16 kHz Int16)")

        self.audioEngine = engine
        self.playerNode = player
        self.playbackFormat = playFmt
    }

    private func playSpeakerPCM(_ pcmData: Data) {
        if !receivedFirstPlaybackChunk {
            receivedFirstPlaybackChunk = true
            blog("live", "first playback PCM chunk arrived (\(pcmData.count) B)")
        }
        guard let player = playerNode,
              let format = playbackFormat,
              let engine = audioEngine,
              engine.isRunning else { return }

        let sampleCount = pcmData.count / MemoryLayout<Int16>.size
        guard sampleCount > 0,
              let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(sampleCount)),
              let floatChannel = buffer.floatChannelData?[0] else { return }

        buffer.frameLength = AVAudioFrameCount(sampleCount)
        pcmData.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return }
            let invScale: Float = 1.0 / 32768.0
            for i in 0..<sampleCount {
                let lo = UInt16(base.load(fromByteOffset: i * 2, as: UInt8.self))
                let hi = UInt16(base.load(fromByteOffset: i * 2 + 1, as: UInt8.self))
                let sample = Int16(bitPattern: lo | (hi << 8))
                floatChannel[i] = Float(sample) * invScale
            }
        }

        pendingBuffers += 1
        isSpeaking = true
        let gen = sessionGen
        player.scheduleBuffer(buffer) { [weak self] in
            Task { @MainActor in
                guard let self, self.sessionGen == gen else { return }
                self.pendingBuffers = max(0, self.pendingBuffers - 1)
                if self.pendingBuffers == 0 {
                    self.isSpeaking = false
                }
            }
        }
        if !player.isPlaying {
            player.play()
        }
    }

    private func handleBargeIn() {
        guard let player = playerNode else { return }
        player.stop()
        player.play()
        pendingBuffers = 0
        isSpeaking = false
        modelTurnEnded = true
    }

    // MARK: WebSocket Receive & Protocol

    private func startReceiveLoop(task: URLSessionWebSocketTask, gen: Int) {
        receiveTask?.cancel()
        receiveTask = Task { [weak self] in
            while !Task.isCancelled {
                do {
                    let message = try await task.receive()
                    guard let self, gen == self.sessionGen else { return }
                    switch message {
                    case .data(let data):
                        self.handleBinaryMessage(data)
                    case .string(let text):
                        self.handleJSONMessage(text, gen: gen)
                    @unknown default:
                        break
                    }
                } catch {
                    guard let self, gen == self.sessionGen else { return }
                    if self.state.isActive {
                        self.fail("Connection closed: \(error.localizedDescription)", gen: gen)
                    }
                    return
                }
            }
        }
    }

    private func handleBinaryMessage(_ data: Data) {
        guard let first = data.first, first == Self.prefixSpeakerPCM, data.count > 1 else {
            return
        }
        let pcm = data.subdata(in: 1..<data.count)
        playSpeakerPCM(pcm)
    }

    private func handleJSONMessage(_ text: String, gen: Int) {
        guard let raw = text.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: raw) as? [String: Any],
              let type = obj["type"] as? String else {
            return
        }

        switch type {
        case "ready":
            let model = obj["model"] as? String ?? "gemini"
            let voice = obj["voice"] as? String ?? activeVoice
            activeVoice = voice
            state = .live
            blog("live", "ready (model: \(model), voice: \(voice))")

        case "transcript":
            let role = obj["role"] as? String ?? ""
            let chunk = obj["text"] as? String ?? ""
            guard !chunk.isEmpty else { return }
            if role == "user" {
                if userTurnEnded {
                    userTranscript = ""
                    userTurnEnded = false
                }
                userTranscript = Self.appendTranscript(userTranscript, chunk: chunk)
            } else if role == "model" {
                if modelTurnEnded {
                    modelTranscript = ""
                    modelTurnEnded = false
                }
                modelTranscript = Self.appendTranscript(modelTranscript, chunk: chunk)
            }

        case "interrupted":
            handleBargeIn()
            blog("live", "interrupted (barge-in)")

        case "turn_complete":
            userTurnEnded = true
            modelTurnEnded = true
            if pendingBuffers == 0 { isSpeaking = false }

        case "tool":
            let name = obj["name"] as? String ?? "tool"
            let status = obj["status"] as? String ?? ""
            let summary = obj["summary"] as? String ?? ""
            let parts = [name, status, summary].filter { !$0.isEmpty }
            lastToolStatus = parts.joined(separator: " · ")
            blog("live", "tool: \(lastToolStatus ?? name)")

        case "go_away":
            let detail = obj["detail"] as? String ?? "Session expiring"
            lastToolStatus = detail
            blog("live", "go_away: \(detail)")

        case "error":
            let message = obj["message"] as? String ?? "Server error."
            fail(message, gen: gen)

        default:
            break
        }
    }

    private static func appendTranscript(_ current: String, chunk: String) -> String {
        var next = current + chunk
        if next.count > maxTranscriptChars {
            next = String(next.suffix(maxTranscriptChars))
        }
        return next
    }

    private func sendJSON(_ object: [String: Any], on task: URLSessionWebSocketTask) {
        guard let data = try? JSONSerialization.data(withJSONObject: object),
              let text = String(data: data, encoding: .utf8) else { return }
        task.send(.string(text)) { error in
            if let error {
                blog("live", "JSON send failed: \(error.localizedDescription)")
            }
        }
    }

    // MARK: Error & Cleanup

    private func fail(_ message: String, gen: Int) {
        guard gen == sessionGen else { return }
        sessionGen += 1
        blog("live", "error: \(message)")
        if let task = socketTask {
            task.cancel(with: .normalClosure, reason: nil)
        }
        cleanupResources()
        state = .error(message)
        onAfterStop?()
    }

    private func cleanupResources() {
        receiveTask?.cancel()
        receiveTask = nil
        socketTask = nil
        urlSession?.invalidateAndCancel()
        urlSession = nil

        if let engine = audioEngine {
            engine.inputNode.removeTap(onBus: 0)
            if engine.isRunning { engine.stop() }
        }
        playerNode?.stop()
        audioEngine = nil
        playerNode = nil
        playbackFormat = nil
        pendingBuffers = 0
        isSpeaking = false
        receivedFirstPlaybackChunk = false

        releaseAudioSession()
    }
}

private enum LiveAudioError: LocalizedError {
    case microphoneUnavailable
    case formatUnavailable(String)

    var errorDescription: String? {
        switch self {
        case .microphoneUnavailable:
            return "The microphone isn't available right now."
        case .formatUnavailable(let what):
            return "Unable to set up audio format (\(what))."
        }
    }
}

/// Thread-safe accumulator that emits fixed-size binary frames prefixed with 0x01.
private final class MicChunkAccumulator: @unchecked Sendable {
    private let lock = NSLock()
    private let chunkSize: Int
    private let prefix: UInt8
    private var buffer = Data()
    private var sentFirst = false

    init(chunkSize: Int, prefix: UInt8) {
        self.chunkSize = chunkSize
        self.prefix = prefix
    }

    func markFirstFrameSent() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        if sentFirst { return false }
        sentFirst = true
        return true
    }

    func appendAndDrain(_ data: Data) -> [Data] {
        lock.lock()
        defer { lock.unlock() }
        buffer.append(data)
        var out: [Data] = []
        while buffer.count >= chunkSize {
            var frame = Data(capacity: 1 + chunkSize)
            frame.append(prefix)
            frame.append(buffer.prefix(chunkSize))
            buffer.removeFirst(chunkSize)
            out.append(frame)
        }
        return out
    }
}

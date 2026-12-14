import Foundation
import CoreMedia
import UIKit
import MWDATCore
import MWDATCamera

/// Owns the Meta toolkit: registration, the device session, and one camera stream.
///
/// Video comes from the glasses as HEVC (hvc1) over Bluetooth Classic and is
/// forwarded as-is, with no re-encode, so the phone does very little work.
@MainActor
final class GlassesModel: ObservableObject {
    @Published var registration = "Unknown"
    @Published var isRegistered = false
    @Published var deviceCount = 0
    @Published var glassesReady = false
    @Published var deviceDetail = "none seen"
    @Published var needsFirmwareUpdate = false
    @Published var sessionState = "none"
    @Published var streamState = "stopped"
    @Published var streamRunning = false
    @Published var frames = 0
    @Published var fps = 0.0
    @Published var bytesPerSecond = 0
    @Published var socketState = "off"
    @Published var lastError: String?
    @Published var lastPhoto: UIImage?
    @Published var screenState = ""
    @Published var screenText = ""
    @Published var screenBusy = false

    /// Every glasses photo also goes here (main actor). The controls use it to
    /// pass photos to the conductor during a capture.
    var onPhoto: ((Data) -> Void)?

    private var session: DeviceSession?
    private var camera: MWDATCamera.Camera?
    private var stream: MWDATCamera.Stream?
    private var tokens: [any AnyListenerToken] = []
    private var watchers: [Task<Void, Never>] = []
    private var ticker: Task<Void, Never>?
    private let counter = FrameCounter()
    private let socket = BridgeSocket()
    /// One selector for the app's life. A selector made at the moment of the tap
    /// has not heard about the glasses yet and makes createSession throw
    /// noEligibleDevice, so this one is made at launch and kept.
    private var selector: AutoDeviceSelector?
    private var serverURL: URL?
    private var serverToken = ""
    private var reconnectTask: Task<Void, Never>?

    private let sessionStartTimeout: UInt64 = 15

    // MARK: Registration

    func start() {
        guard watchers.isEmpty else { return }
        socket.onMessage = { [weak self] type, payload in
            Task { @MainActor in self?.serverMessage(type, payload) }
        }
        socket.onState = { [weak self] state in
            Task { @MainActor in self?.socketChanged(state) }
        }
        let sel = AutoDeviceSelector(wearables: Wearables.shared)
        selector = sel
        watchers.append(Task { [weak self] in
            for await id in sel.activeDeviceStream() {
                self?.glassesReady = (id != nil)
            }
        })
        watchers.append(Task { [weak self] in
            for await state in Wearables.shared.registrationStateStream() {
                guard let self else { return }
                self.registration = String(describing: state)
                self.isRegistered = (state == .registered)
            }
        })
        watchers.append(Task { [weak self] in
            for await devices in Wearables.shared.devicesStream() {
                guard let self else { return }
                self.deviceCount = devices.count
                self.describeDevices(devices)
            }
        })
    }

    func register() {
        Task {
            do {
                // Hands off to the Meta AI app; you approve there and come back here.
                try await Wearables.shared.startRegistration()
                lastError = nil
            } catch {
                lastError = "Registration failed: \(error)"
            }
        }
    }

    private func describeDevices(_ ids: [DeviceIdentifier]) {
        var lines: [String] = []
        var update = false
        for id in ids {
            guard let d = Wearables.shared.deviceForIdentifier(id) else { continue }
            let compat = d.compatibility()
            if compat == .deviceUpdateRequired { update = true }
            lines.append("\(d.nameOrId()): link \(d.linkState), \(compat)")
        }
        deviceDetail = lines.isEmpty ? "none seen" : lines.joined(separator: "\n")
        needsFirmwareUpdate = update
    }

    func openFirmwareUpdate() {
        Task {
            do { try await Wearables.shared.openFirmwareUpdate() }
            catch { lastError = "Could not open the update in Meta AI: \(error)" }
        }
    }

    /// Waits up to `seconds` for the selector to pick a pair of glasses.
    private func waitForGlasses(seconds: UInt64) async -> Bool {
        guard let sel = selector else { return false }
        if sel.activeDevice != nil { return true }
        return await withTaskGroup(of: Bool.self) { group in
            group.addTask {
                for await id in sel.activeDeviceStream() where id != nil { return true }
                return false
            }
            group.addTask {
                try? await Task.sleep(nanoseconds: seconds * 1_000_000_000)
                return false
            }
            let first = await group.next() ?? false
            group.cancelAll()
            return first
        }
    }

    // MARK: Session

    private func ensureSession() async throws -> DeviceSession {
        if let s = session, s.state == .stopped { session = nil }
        if session == nil {
            if selector == nil { start() }
            guard await waitForGlasses(seconds: 10), let sel = selector else {
                throw BridgeError.noGlasses
            }
            let s = try Wearables.shared.createSession(deviceSelector: sel)
            session = s
            watchers.append(Task { [weak self] in
                for await state in s.stateStream() {
                    guard let self, self.session === s else { return }
                    self.sessionState = String(describing: state)
                    if state == .stopped { self.session = nil; self.clearStream() }
                }
            })
            watchers.append(Task { [weak self] in
                for await error in s.errorStream() { self?.lastError = "Session: \(error)" }
            })
        }
        guard let s = session else { throw BridgeError.noSession }
        if s.state == .started { return s }

        // Take the state stream before start() so no change is missed.
        let states = s.stateStream()
        if s.state == .idle { try s.start() }
        let timeout = sessionStartTimeout
        let started = await withTaskGroup(of: Bool.self) { group in
            group.addTask {
                for await state in states {
                    if state == .started { return true }
                    if state == .stopped { return false }
                }
                return false
            }
            group.addTask {
                try? await Task.sleep(nanoseconds: timeout * 1_000_000_000)
                return false
            }
            let first = await group.next() ?? false
            group.cancelAll()
            return first
        }
        guard started else {
            s.stop()
            session = nil
            throw BridgeError.sessionDidNotStart
        }
        return s
    }

    // MARK: For the controls (VoiceController)

    /// The device session, started if needed. Inputs and Speech hang off it.
    func controlSession() async throws -> DeviceSession { try await ensureSession() }

    /// The glasses the selector picked, for Voice Invocations.
    var activeDevice: DeviceIdentifier? { selector?.activeDevice }

    /// Takes one photo, starting the camera first if it is not running.
    func capturePhotoStartingStream() async {
        if !streamRunning {
            await startStream()
            // Give the camera a moment to deliver frames before asking for a still.
            try? await Task.sleep(nanoseconds: 1_200_000_000)
        }
        takePhoto()
    }

    // MARK: Video

    func startStream() async {
        guard !streamRunning else { return }
        do {
            // Ask Meta AI only when the camera is not already granted. Calling
            // requestPermission every time sends him to the Meta AI app on
            // every start, even after "Always allow".
            var status = try await Wearables.shared.checkPermissionStatus(.camera)
            if status != .granted {
                status = try await Wearables.shared.requestPermission(.camera)
            }
            guard status == .granted else {
                lastError = "Camera access was not granted (\(status)). Approve it in the Meta AI app."
                return
            }
            let s = try await ensureSession()
            let config = StreamConfiguration(videoCodec: .hvc1,
                                             audioCodec: nil,
                                             resolution: .high,
                                             frameRate: 15)
            guard let cam = try s.addCamera(config: config) else { throw BridgeError.noCamera }
            let st = cam.stream

            counter.reset()
            let counter = self.counter
            let socket = self.socket
            // Called on the toolkit's own thread. Copy the bytes and return quickly
            // so the toolkit gets its frame buffer back.
            tokens.append(st.videoFramePublisher.listen { frame in
                let packet = HEVCPacket.from(frame.sampleBuffer)
                counter.add(bytes: packet?.data.count ?? 0)
                if let packet { socket.sendVideo(packet) }
            })
            tokens.append(st.statePublisher.listen { [weak self] state in
                Task { @MainActor in self?.streamState = String(describing: state) }
            })
            tokens.append(st.errorPublisher.listen { [weak self] error in
                Task { @MainActor in self?.lastError = "Stream: \(error)" }
            })
            tokens.append(st.photoDataPublisher.listen { [weak self] photo in
                let data = photo.data
                socket.sendPhoto(data)
                Task { @MainActor in
                    self?.lastPhoto = UIImage(data: data)
                    self?.onPhoto?(data)
                }
            })

            camera = cam
            stream = st
            streamRunning = true
            lastError = nil
            st.start()
            startTicker()
        } catch {
            lastError = "Could not start video: \(error)"
            clearStream()
        }
    }

    func takePhoto() {
        guard let stream, stream.capturePhoto(format: .jpeg) else {
            lastError = "The glasses did not take a photo."
            return
        }
    }

    func stopStream() {
        stream?.stop()
        camera?.stop()
        clearStream()
    }

    private func clearStream() {
        let old = tokens
        tokens = []
        Task { for t in old { await t.cancel() } }
        stream = nil
        camera = nil
        streamRunning = false
        ticker?.cancel()
        ticker = nil
        fps = 0
        bytesPerSecond = 0
    }

    private func startTicker() {
        ticker?.cancel()
        ticker = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                guard let self else { return }
                let snap = self.counter.tick()
                self.frames = snap.total
                self.fps = snap.fps
                self.bytesPerSecond = snap.bytesPerSecond
                self.socket.sendStats(frames: snap.total, fps: snap.fps, bytesPerSecond: snap.bytesPerSecond)
            }
        }
    }

    // MARK: Server link

    func connectServer(url: String, token: String) {
        guard let u = URL(string: url) else { return }
        serverURL = u
        serverToken = token
        reconnectTask?.cancel()
        socket.connect(url: u, token: token)
    }

    func disconnectServer() {
        serverURL = nil
        reconnectTask?.cancel()
        socket.disconnect()
    }

    /// The link drops whenever iOS pauses the app, for example while Meta AI asks
    /// for camera access. Reconnect on our own until the user taps Disconnect.
    private func socketChanged(_ state: String) {
        socketState = state
        guard state == "dropped" || state == "failed", serverURL != nil else { return }
        reconnectTask?.cancel()
        reconnectTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            guard !Task.isCancelled, let self, let u = self.serverURL else { return }
            self.socketState = "reconnecting"
            self.socket.connect(url: u, token: self.serverToken)
        }
    }

    // MARK: Read screen

    /// Point the glasses at a screen and hold still: the server keeps the next
    /// 2 seconds of video, stacks the frames to remove moiré, and reads the text.
    func readScreen() {
        guard streamRunning, socketState == "connected" else {
            screenState = "Start video and connect to the server first."
            return
        }
        screenBusy = true
        screenState = "Hold still for 2 seconds..."
        socket.requestScreenCapture(seconds: 2)
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: 2_200_000_000)
            guard let self, self.screenBusy else { return }
            self.screenState = "Reading..."
        }
    }

    private func serverMessage(_ type: String, _ payload: [String: Any]) {
        guard type == "screen.result" else { return }
        screenBusy = false
        let text = payload["text"] as? String ?? ""
        let error = payload["error"] as? String
        if (payload["state"] as? String) == "done" {
            screenText = text.isEmpty ? "(no text found)" : text
            screenState = error ?? "Done. Copy it below or see the picture on the EVO-X1 page."
        } else {
            screenState = "Did not work: " + (error ?? "unknown problem")
        }
    }

    /// Called when the app comes back to the front.
    func appBecameActive() {
        if let u = serverURL, socketState != "connected", socketState != "connecting" {
            socket.connect(url: u, token: serverToken)
        }
    }
}

enum BridgeError: LocalizedError {
    case noSession, sessionDidNotStart, noCamera, noGlasses
    var errorDescription: String? {
        switch self {
        case .noSession: return "No glasses session. Put the glasses on and open the hinges."
        case .sessionDidNotStart: return "The glasses did not start a session in time. Try again."
        case .noCamera: return "These glasses did not offer a camera to this app."
        case .noGlasses: return "No glasses ready. Put them on, open the hinges, check Meta AI shows them connected, then try again."
        }
    }
}

/// Counts frames from the toolkit's thread; read once a second on the main actor.
final class FrameCounter: @unchecked Sendable {
    private let lock = NSLock()
    private var total = 0
    private var windowFrames = 0
    private var windowBytes = 0
    private var windowStart = Date()

    func reset() {
        lock.lock(); total = 0; windowFrames = 0; windowBytes = 0; windowStart = Date(); lock.unlock()
    }

    func add(bytes: Int) {
        lock.lock(); total += 1; windowFrames += 1; windowBytes += bytes; lock.unlock()
    }

    func tick() -> (total: Int, fps: Double, bytesPerSecond: Int) {
        lock.lock(); defer { lock.unlock() }
        let elapsed = max(Date().timeIntervalSince(windowStart), 0.001)
        let result = (total, Double(windowFrames) / elapsed, Int(Double(windowBytes) / elapsed))
        windowFrames = 0; windowBytes = 0; windowStart = Date()
        return result
    }
}

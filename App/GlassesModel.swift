import Foundation
import CoreImage
import CoreMedia
import UIKit
import VideoToolbox
import MWDATCore
import MWDATCamera
import BridgeCore

/// Owns the Meta toolkit: registration, the device list, the one device
/// session, and the camera stream.
///
/// Video comes from the glasses as HEVC (hvc1) over Bluetooth Classic and is
/// forwarded as-is, with no re-encode. hvc1 is also the only format that keeps
/// delivering while the app is in the background.
@MainActor
final class GlassesModel: ObservableObject {
    @Published private(set) var registration: Registration = .unknown
    @Published private(set) var deviceCount = 0
    @Published private(set) var glassesReady = false
    @Published private(set) var glassesName: String?
    @Published private(set) var linkConnected = false
    @Published private(set) var needsFirmwareUpdate = false
    @Published private(set) var needsGlassesAppUpdate = false
    @Published private(set) var battery: Int?
    @Published private(set) var worn: Bool?
    @Published private(set) var hingesOpen: Bool?
    @Published private(set) var sessionState = "none"
    @Published private(set) var streamState = "stopped"
    @Published private(set) var streamRunning = false
    @Published private(set) var frames = 0
    @Published private(set) var fps = 0.0
    @Published private(set) var bytesPerSecond = 0
    @Published private(set) var lastPhoto: UIImage?
    @Published var lastError: String?

    /// Every glasses photo (main actor).
    var onPhoto: ((Data) -> Void)?
    /// Throttled ~1 fps JPEG frames (~640px, q=0.55) for Gemini Live vision (main actor).
    var onLiveFrame: ((Data) -> Void)? {
        didSet { liveFrameEncoder.setEnabled(onLiveFrame != nil) }
    }
    /// The glasses were put back on (after being taken off).
    var onDonned: (() -> Void)?
    /// The device session ended (glasses off, out of range, toolkit stopped it).
    var onSessionEnded: (() -> Void)?
    /// The selector found (true) or lost (false) the glasses.
    var onReadyChanged: ((Bool) -> Void)?

    weak var media: MediaSender?

    private var session: DeviceSession?
    private var camera: MWDATCamera.Camera?
    private var stream: MWDATCamera.Stream?
    private var streamTokens: [any AnyListenerToken] = []
    private var deviceTokens: [any AnyListenerToken] = []
    private var watchedDevice: DeviceIdentifier?
    private var watchers: [Task<Void, Never>] = []
    private var sessionWatchers: [Task<Void, Never>] = []
    private var ticker: Task<Void, Never>?
    private let counter = FrameCounter()
    private let liveFrameEncoder = LiveFrameEncoder(interval: 1.0, maxDimension: 640, jpegQuality: 0.55)
    /// One selector for the app's life. A selector made at the moment of a tap
    /// hasn't heard about the glasses yet and makes createSession throw
    /// noEligibleDevice, so this one is made at launch and kept.
    private var selector: AutoDeviceSelector?
    private var sessionStarting: Task<DeviceSession, Error>?

    private let sessionStartTimeout: UInt64 = 15

    // MARK: Start

    func start() {
        guard watchers.isEmpty else { return }
        let sel = AutoDeviceSelector(wearables: Wearables.shared)
        selector = sel
        watchers.append(Task { [weak self] in
            for await id in sel.activeDeviceStream() {
                guard let self else { return }
                let ready = id != nil
                let changed = ready != self.glassesReady
                self.glassesReady = ready
                self.watchDevice(id)
                if changed {
                    blog("glasses", ready ? "glasses ready" : "glasses gone")
                    self.onReadyChanged?(ready)
                }
            }
        })
        watchers.append(Task { [weak self] in
            for await state in Wearables.shared.registrationStateStream() {
                guard let self else { return }
                self.registration = GlassesModel.map(state)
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

    private static func map(_ s: RegistrationState) -> Registration {
        switch s {
        case .registered: return .registered
        case .registering: return .registering
        case .available: return .notRegistered
        case .unavailable: return .unavailable
        @unknown default: return .unknown
        }
    }

    func register() {
        Task {
            do {
                // Hands off to the Meta AI app; you approve there and come back here.
                try await Wearables.shared.startRegistration()
                lastError = nil
            } catch {
                lastError = "Meta AI registration didn't start: \(error.localizedDescription)"
                blog("glasses", lastError ?? "")
            }
        }
    }

    func openFirmwareUpdate() {
        Task {
            do { try await Wearables.shared.openFirmwareUpdate() }
            catch { lastError = "Couldn't open the update in Meta AI: \(error.localizedDescription)" }
        }
    }

    func openGlassesAppUpdate() {
        Task {
            do { try await Wearables.shared.openDATGlassesAppUpdate() }
            catch { lastError = "Couldn't open the update in Meta AI: \(error.localizedDescription)" }
        }
    }

    // MARK: Devices

    private func describeDevices(_ ids: [DeviceIdentifier]) {
        var update = false
        var appUpdate = false
        var connected = false
        var name: String?
        for id in ids {
            guard let d = Wearables.shared.deviceForIdentifier(id) else { continue }
            let compat = d.compatibility()
            if compat == .deviceUpdateRequired { update = true }
            if compat == .sdkUpdateRequired { appUpdate = true }
            if d.linkState == .connected { connected = true }
            if name == nil || d.linkState == .connected { name = d.nameOrId() }
        }
        needsFirmwareUpdate = update
        needsGlassesAppUpdate = appUpdate
        linkConnected = connected
        glassesName = name
    }

    /// Follows battery, worn and hinge state of the selected glasses.
    private func watchDevice(_ id: DeviceIdentifier?) {
        guard id != watchedDevice else { return }
        watchedDevice = id
        let old = deviceTokens
        deviceTokens = []
        Task { for t in old { await t.cancel() } }
        guard let id, let device = Wearables.shared.deviceForIdentifier(id) else {
            battery = nil; worn = nil; hingesOpen = nil
            return
        }
        apply(device.batteryLevel, device.donState, device.hingeState, device.linkState)
        deviceTokens.append(device.addDeviceStateListener { [weak self] state in
            Task { @MainActor in
                self?.apply(state.batteryLevel, state.donState, state.hingeState, state.linkState)
            }
        })
    }

    private func apply(_ batteryLevel: Int?, _ don: DonState, _ hinge: HingeState, _ link: LinkState) {
        battery = batteryLevel
        let wasWorn = worn
        switch don {
        case .donned: worn = true
        case .doffed: worn = false
        default: worn = nil
        }
        switch hinge {
        case .open: hingesOpen = true
        case .closed: hingesOpen = false
        default: hingesOpen = nil
        }
        if link == .connected { linkConnected = true } else if link == .disconnected { linkConnected = false }
        if wasWorn == false && worn == true {
            blog("glasses", "put back on")
            onDonned?()
        }
    }

    /// Waits up to `seconds` for the selector to pick a pair of glasses.
    func waitForGlasses(seconds: UInt64) async -> Bool {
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

    /// The glasses the selector picked, for Voice Invocations.
    var activeDevice: DeviceIdentifier? { selector?.activeDevice }

    // MARK: Permissions (Meta AI)

    /// Checks without asking. Needs glasses connected.
    func permission(_ p: Permission) async -> PermissionState {
        guard glassesReady else { return .cannotCheck("Connect the glasses to check.") }
        do {
            let status = try await Wearables.shared.checkPermissionStatus(p)
            return status == .granted ? .granted : .notAsked
        } catch {
            return .cannotCheck("Couldn't check: \(error.localizedDescription)")
        }
    }

    /// Asks Meta AI only when not already granted, so "Always allow" isn't
    /// asked again on every start.
    @discardableResult
    func ensurePermission(_ p: Permission) async -> Bool {
        do {
            var status = try await Wearables.shared.checkPermissionStatus(p)
            if status != .granted { status = try await Wearables.shared.requestPermission(p) }
            return status == .granted
        } catch {
            lastError = "Meta AI permission: \(error.localizedDescription)"
            return false
        }
    }

    // MARK: Session

    /// The device session, started if needed. Inputs, Speech and the camera hang off it.
    func controlSession() async throws -> DeviceSession {
        if let s = session, s.state == .started { return s }
        if let running = sessionStarting { return try await running.value }
        let t = Task { try await self.startSession() }
        sessionStarting = t
        defer { sessionStarting = nil }
        return try await t.value
    }

    var hasLiveSession: Bool { session?.state == .started }

    private func startSession() async throws -> DeviceSession {
        if let s = session, s.state == .stopped { dropSession() }
        if session == nil {
            if selector == nil { start() }
            guard await waitForGlasses(seconds: 10), let sel = selector else { throw BridgeError.noGlasses }
            let s = try Wearables.shared.createSession(deviceSelector: sel)
            session = s
            sessionWatchers.append(Task { [weak self] in
                for await state in s.stateStream() {
                    guard let self, self.session === s else { return }
                    self.sessionState = String(describing: state)
                    if state == .stopped {
                        blog("glasses", "session stopped")
                        self.dropSession()
                        self.clearStream()
                        self.onSessionEnded?()
                    }
                }
            })
            sessionWatchers.append(Task { [weak self] in
                for await error in s.errorStream() {
                    self?.lastError = "Glasses session: \(error.localizedDescription)"
                    blog("glasses", "session error: \(error)")
                }
            })
        }
        guard let s = session else { throw BridgeError.noSession }
        if s.state == .started { return s }
        if s.state == .paused { s.resume() }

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
        guard started || s.state == .started else {
            s.stop()
            dropSession()
            throw BridgeError.sessionDidNotStart
        }
        return s
    }

    private func dropSession() {
        session = nil
        sessionState = "none"
        let old = sessionWatchers
        sessionWatchers = []
        for t in old { t.cancel() }
    }

    // MARK: Video

    /// Takes one photo, starting the camera first if it isn't running.
    func capturePhotoStartingStream() async {
        if !streamRunning {
            guard await startStream() == .running else { return }
            // Give the camera a moment to deliver frames before asking for a still.
            try? await Task.sleep(nanoseconds: 1_200_000_000)
        }
        takePhoto()
    }

    enum VideoStart: Equatable {
        case running, noGlasses, notAllowed, failed(String)
    }

    /// Starts the camera.
    @discardableResult
    func startStream() async -> VideoStart {
        if streamRunning { return .running }
        guard await waitForGlasses(seconds: 8) else {
            lastError = BridgeError.noGlasses.localizedDescription
            return .noGlasses
        }
        guard await ensurePermission(.camera) else {
            lastError = "The glasses camera isn't allowed. Allow it in Meta AI."
            return .notAllowed
        }
        do {
            let s = try await controlSession()
            let config = StreamConfiguration(videoCodec: .hvc1, audioCodec: nil, resolution: .high, frameRate: 15)
            guard let cam = try s.addCamera(config: config) else { throw BridgeError.noCamera }
            let st = cam.stream

            counter.reset()
            let counter = self.counter
            let media = self.media
            let encoder = self.liveFrameEncoder
            encoder.onJPEG = { [weak self] jpeg in
                Task { @MainActor in
                    self?.onLiveFrame?(jpeg)
                }
            }
            // Called on the toolkit's own thread. Copy the bytes and return quickly
            // so the toolkit gets its frame buffer back.
            streamTokens.append(st.videoFramePublisher.listen { frame in
                let sample = frame.sampleBuffer
                let packet = HEVCPacket.from(sample)
                counter.add(bytes: packet?.data.count ?? 0)
                if let packet { media?.sendVideo(packet) }
                encoder.consider(sample, isKeyframe: packet?.isKeyframe ?? false)
            })
            streamTokens.append(st.statePublisher.listen { [weak self] state in
                Task { @MainActor in self?.streamState = String(describing: state) }
            })
            streamTokens.append(st.errorPublisher.listen { [weak self] error in
                Task { @MainActor in
                    self?.lastError = "Video: \(error.localizedDescription)"
                    blog("glasses", "stream error: \(error)")
                }
            })
            streamTokens.append(st.photoDataPublisher.listen { [weak self] photo in
                let data = photo.data
                media?.sendPhoto(data)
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
            blog("glasses", "video started")
            return .running
        } catch {
            lastError = "Video didn't start: \(error.localizedDescription)"
            blog("glasses", lastError ?? "")
            clearStream()
            return .failed(error.localizedDescription)
        }
    }

    /// Waits until the first video frames have arrived (up to `seconds`).
    func waitForFrames(seconds: Double) async -> Bool {
        let deadline = Date().addingTimeInterval(seconds)
        let start = counter.total
        while Date() < deadline {
            if counter.total > start + 3 { return true }
            try? await Task.sleep(nanoseconds: 150_000_000)
        }
        return counter.total > start
    }

    @discardableResult
    func takePhoto() -> Bool {
        guard let stream, stream.capturePhoto(format: .jpeg) else {
            lastError = "The glasses didn't take a photo."
            return false
        }
        return true
    }

    func stopStream() {
        stream?.stop()
        camera?.stop()
        clearStream()
        blog("glasses", "video stopped")
    }

    private func clearStream() {
        let old = streamTokens
        streamTokens = []
        Task { for t in old { await t.cancel() } }
        stream = nil
        camera = nil
        streamRunning = false
        streamState = "stopped"
        ticker?.cancel()
        ticker = nil
        fps = 0
        bytesPerSecond = 0
        liveFrameEncoder.reset()
    }

    var statsPayload: [String: JSONValue] {
        ["frames": .number(Double(frames)), "fps": .number((fps * 10).rounded() / 10),
         "bytesPerSecond": .number(Double(bytesPerSecond))]
    }

    var onStats: (() -> Void)?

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
                self.onStats?()
            }
        }
    }
}

enum BridgeError: LocalizedError {
    case noSession, sessionDidNotStart, noCamera, noGlasses
    var errorDescription: String? {
        switch self {
        case .noSession: return "No glasses session. Put the glasses on and open the hinges."
        case .sessionDidNotStart: return "The glasses didn't start a session in time."
        case .noCamera: return "These glasses didn't offer a camera to this app."
        case .noGlasses: return "No glasses connected. Put them on, open the hinges, and check Meta AI shows them connected."
        }
    }
}

/// Counts frames from the toolkit's thread; read once a second on the main actor.
final class FrameCounter: @unchecked Sendable {
    private let lock = NSLock()
    private var _total = 0
    private var windowFrames = 0
    private var windowBytes = 0
    private var windowStart = Date()

    var total: Int { lock.lock(); defer { lock.unlock() }; return _total }

    func reset() {
        lock.lock(); _total = 0; windowFrames = 0; windowBytes = 0; windowStart = Date(); lock.unlock()
    }

    func add(bytes: Int) {
        lock.lock(); _total += 1; windowFrames += 1; windowBytes += bytes; lock.unlock()
    }

    func tick() -> (total: Int, fps: Double, bytesPerSecond: Int) {
        lock.lock(); defer { lock.unlock() }
        let elapsed = max(Date().timeIntervalSince(windowStart), 0.001)
        let result = (_total, Double(windowFrames) / elapsed, Int(Double(windowBytes) / elapsed))
        windowFrames = 0; windowBytes = 0; windowStart = Date()
        return result
    }
}

/// Decodes (when compressed HEVC) and downscales live video frames to ~1 fps JPEG
/// on a utility queue so Meta's callback thread stays non-blocking.
final class LiveFrameEncoder: @unchecked Sendable {
    var onJPEG: ((Data) -> Void)?

    private let interval: TimeInterval
    private let maxDimension: CGFloat
    private let jpegQuality: CGFloat
    private let queue = DispatchQueue(label: "glasses.live.jpeg", qos: .utility)
    private let lock = NSLock()
    private var enabled = false
    private var lastEmit: TimeInterval = 0
    private var decoding = false
    private let ciContext = CIContext(options: [.useSoftwareRenderer: false])
    private let colorSpace = CGColorSpaceCreateDeviceRGB()

    // Owned exclusively by `queue`.
    private var vtSession: VTDecompressionSession?
    private var currentFormat: CMFormatDescription?
    private var hasDecodedKeyframe = false

    init(interval: TimeInterval, maxDimension: CGFloat, jpegQuality: CGFloat) {
        self.interval = interval
        self.maxDimension = maxDimension
        self.jpegQuality = jpegQuality
    }

    func setEnabled(_ value: Bool) {
        lock.lock()
        enabled = value
        lock.unlock()
    }

    func reset() {
        lock.lock()
        lastEmit = 0
        decoding = false
        lock.unlock()
        queue.async { [weak self] in
            self?.tearDownSession()
        }
    }

    func consider(_ sample: CMSampleBuffer, isKeyframe: Bool) {
        let now = ProcessInfo.processInfo.systemUptime
        lock.lock()
        guard enabled, !decoding else { lock.unlock(); return }
        // Feed keyframes into the decoder even before the 1s mark if we have none yet.
        let needKeyframe = !hasDecodedKeyframe
        if !needKeyframe && (now - lastEmit) < interval {
            lock.unlock()
            return
        }
        if needKeyframe && !isKeyframe && CMSampleBufferGetImageBuffer(sample) == nil {
            lock.unlock()
            return
        }
        decoding = true
        let emitNow = (now - lastEmit) >= interval
        if emitNow { lastEmit = now }
        lock.unlock()

        var copied: CMSampleBuffer?
        let copyStatus = CMSampleBufferCreateCopy(allocator: kCFAllocatorDefault, sampleBuffer: sample, sampleBufferOut: &copied)
        guard copyStatus == noErr, let safeSample = copied else {
            lock.lock(); decoding = false; lock.unlock()
            return
        }

        queue.async { [weak self] in
            guard let self else { return }
            defer {
                self.lock.lock()
                self.decoding = false
                self.lock.unlock()
            }
            if let pixel = self.pixelBuffer(from: safeSample, isKeyframe: isKeyframe), emitNow {
                if let jpeg = self.encodeJPEG(from: pixel) {
                    self.onJPEG?(jpeg)
                }
            }
        }
    }

    private func pixelBuffer(from sample: CMSampleBuffer, isKeyframe: Bool) -> CVPixelBuffer? {
        if let direct = CMSampleBufferGetImageBuffer(sample) {
            return direct
        }
        guard let fmt = CMSampleBufferGetFormatDescription(sample) else { return nil }
        let sameFormat = currentFormat.map { CMFormatDescriptionEqual(fmt, otherFormatDescription: $0) } ?? false
        if vtSession == nil || !sameFormat {
            tearDownSession()
            var created: VTDecompressionSession?
            let attrs: [CFString: Any] = [
                kCVPixelBufferPixelFormatTypeKey: kCVPixelFormatType_32BGRA
            ]
            let status = VTDecompressionSessionCreate(
                allocator: kCFAllocatorDefault,
                formatDescription: fmt,
                decoderSpecification: nil,
                imageBufferAttributes: attrs as CFDictionary,
                outputCallback: nil,
                decompressionSessionOut: &created
            )
            guard status == noErr, let session = created else { return nil }
            vtSession = session
            currentFormat = fmt
            hasDecodedKeyframe = false
        }
        guard let session = vtSession else { return nil }
        if !hasDecodedKeyframe && !isKeyframe { return nil }

        var decoded: CVPixelBuffer?
        var infoFlags: VTDecodeInfoFlags = []
        let status = VTDecompressionSessionDecodeFrame(
            session,
            sampleBuffer: sample,
            flags: [],
            infoFlagsOut: &infoFlags
        ) { _, _, imageBuffer, _, _ in
            decoded = imageBuffer
        }
        guard status == noErr, let buffer = decoded else { return nil }
        if isKeyframe {
            lock.lock()
            hasDecodedKeyframe = true
            lock.unlock()
        }
        return buffer
    }

    private func encodeJPEG(from pixelBuffer: CVPixelBuffer) -> Data? {
        let image = CIImage(cvPixelBuffer: pixelBuffer)
        let extent = image.extent
        let maxEdge = max(extent.width, extent.height)
        guard maxEdge > 0 else { return nil }
        let scaled: CIImage
        if maxEdge > maxDimension {
            let scale = maxDimension / maxEdge
            scaled = image.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
        } else {
            scaled = image
        }
        let options: [CIImageRepresentationOption: Any] = [
            kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: jpegQuality
        ]
        return ciContext.jpegRepresentation(of: scaled, colorSpace: colorSpace, options: options)
    }

    private func tearDownSession() {
        if let session = vtSession {
            VTDecompressionSessionInvalidate(session)
        }
        vtSession = nil
        currentFormat = nil
        lock.lock()
        hasDecodedKeyframe = false
        lock.unlock()
    }
}

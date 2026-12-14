import Foundation
import Network
import BridgeCore

/// Owns both links to EVO-X1 and the health check. Everything connects by
/// itself on launch and on coming to the front, retries with backoff, and
/// reconnects at once when the network changes. Nobody taps Connect.
@MainActor
final class ConnectionManager: ObservableObject {
    @Published private(set) var endpoints: ServerEndpoints
    @Published private(set) var control: LinkStatus = .off
    @Published private(set) var media: LinkStatus = .off
    @Published private(set) var reach: ServerReach = .unknown
    @Published private(set) var welcome: ServerWelcome?
    @Published private(set) var networkUp = true
    @Published private(set) var lastHealthCheck: Date?

    /// Messages from /control and /glasses.
    var onControl: ((Envelope) -> Void)?
    var onMedia: ((Envelope) -> Void)?
    /// Build the hello for each link when it opens.
    var controlHello: (() -> [String: JSONValue])?
    var mediaHello: (() -> [String: JSONValue])?
    /// The control link just came up (fetch history, re-send capabilities).
    var onControlUp: (() -> Void)?

    let controlLink = WebSocketLink(name: "control")
    let mediaLink: WebSocketLink
    let mediaSender: MediaSender

    private let monitor = NWPathMonitor()
    private var started = false
    private var healthTask: Task<Void, Never>?
    private var healthLoop: Task<Void, Never>?
    private var outbox: [(Envelope, Date)] = []
    private var lastPathStatus: NWPath.Status?

    static let hostKey = "serverHost"

    init() {
        let d = UserDefaults.standard
        if let saved = d.string(forKey: ConnectionManager.hostKey), let e = ServerEndpoints(host: saved) {
            endpoints = e
        } else if let migrated = ServerEndpoints.migrate(serverURL: d.string(forKey: "serverURL"),
                                                         controlURL: d.string(forKey: "controlURL")),
                  let e = ServerEndpoints(host: migrated) {
            endpoints = e
            d.set(e.host, forKey: ConnectionManager.hostKey)
        } else {
            endpoints = .default
        }
        // The old per-link addresses are folded into the host setting above.
        d.removeObject(forKey: "serverURL")
        d.removeObject(forKey: "controlURL")
        let m = WebSocketLink(name: "media")
        mediaLink = m
        mediaSender = MediaSender(link: m)
    }

    var token: String { Keychain.read("deviceToken") ?? "" }

    private var headers: [String: String] {
        let t = token
        return t.isEmpty ? [:] : ["Authorization": "Bearer \(t)"]
    }

    // MARK: Life cycle

    func start() {
        guard !started else { return }
        started = true
        controlLink.onStatus = { [weak self] s in self?.controlStatus(s) }
        mediaLink.onStatus = { [weak self] s in self?.mediaStatus(s) }
        controlLink.onEnvelope = { [weak self] e in self?.onControl?(e) }
        mediaLink.onEnvelope = { [weak self] e in self?.onMedia?(e) }
        controlLink.onOpen = { [weak self] in self?.controlOpened() }
        mediaLink.onOpen = { [weak self] in self?.mediaOpened() }

        monitor.pathUpdateHandler = { [weak self] path in
            let status = path.status
            Task { @MainActor in self?.pathChanged(status) }
        }
        monitor.start(queue: DispatchQueue(label: "io.local.glassesbridge.path"))

        connectAll()
        startHealthLoop()
    }

    private func connectAll() {
        controlLink.start(url: endpoints.control, headers: headers)
        mediaLink.start(url: endpoints.media, headers: headers)
        checkHealth()
    }

    /// App came to the front, or the person asked: try everything now.
    func reconnectNow() {
        guard started else { start(); return }
        controlLink.reconnectNow()
        mediaLink.reconnectNow()
        checkHealth()
    }

    func setHost(_ raw: String) -> Bool {
        guard let e = ServerEndpoints(host: raw) else { return false }
        UserDefaults.standard.set(e.host, forKey: ConnectionManager.hostKey)
        guard e != endpoints else { return true }
        endpoints = e
        welcome = nil
        reach = .unknown
        if started { connectAll() }
        return true
    }

    /// The device token changed: reconnect with the new header.
    func credentialsChanged() {
        guard started else { return }
        controlLink.stop()
        mediaLink.stop()
        connectAll()
    }

    private func pathChanged(_ status: NWPath.Status) {
        let wasUp = networkUp
        networkUp = (status == .satisfied)
        defer { lastPathStatus = status }
        guard lastPathStatus != nil else { return } // first report at start
        blog("net", "network \(status == .satisfied ? "up" : "down")")
        if networkUp {
            // A new route (Wi-Fi to cellular, Tailscale on) usually kills open sockets silently.
            reconnectNow()
        } else if wasUp {
            reach = .unreachable("This iPhone has no network.")
        }
    }

    // MARK: Links

    private func controlStatus(_ s: LinkStatus) {
        let was = control
        control = s
        if case .retrying = s, was == .connected { checkHealth() }
        if case .retrying = s, case .unknown = reach { checkHealth() }
    }

    private func mediaStatus(_ s: LinkStatus) { media = s }

    private func controlOpened() {
        controlLink.send(Envelope(type: "hello", payload: controlHello?() ?? [:]))
        let now = Date()
        let pending = outbox.filter { now.timeIntervalSince($0.1) < 15 }.map(\.0)
        outbox.removeAll()
        for e in pending { controlLink.send(e) }
        onControlUp?()
        if reach.report == nil { checkHealth() }
    }

    private func mediaOpened() {
        mediaSender.linkOpened()
        mediaLink.send(Envelope(type: "hello", payload: mediaHello?() ?? [:]))
    }

    func noteWelcome(_ w: ServerWelcome) { welcome = w }

    /// Sends on /control. While the link is down the message waits up to 15 s
    /// for it to come back (a double tap right as the phone wakes still works).
    @discardableResult
    func sendControl(_ type: String, _ payload: [String: JSONValue] = [:], queueIfOffline: Bool = false) -> Bool {
        let env = Envelope(type: type, payload: payload)
        if control.isConnected {
            controlLink.send(env)
            return true
        }
        if queueIfOffline {
            outbox.append((env, Date()))
            if outbox.count > 20 { outbox.removeFirst(outbox.count - 20) }
            controlLink.reconnectNow()
        }
        return false
    }

    func sendMedia(_ type: String, _ payload: [String: JSONValue] = [:]) -> Bool {
        guard media.isConnected else { return false }
        mediaLink.send(Envelope(type: type, payload: payload))
        return true
    }

    /// Waits up to `seconds` for /control to be up. Used by Siri and the Action button.
    func waitForControl(seconds: Double) async -> Bool {
        if control.isConnected { return true }
        reconnectNow()
        let deadline = Date().addingTimeInterval(seconds)
        while Date() < deadline {
            try? await Task.sleep(nanoseconds: 200_000_000)
            if control.isConnected { return true }
        }
        return false
    }

    func waitForMedia(seconds: Double) async -> Bool {
        if media.isConnected { return true }
        mediaLink.reconnectNow()
        let deadline = Date().addingTimeInterval(seconds)
        while Date() < deadline {
            try? await Task.sleep(nanoseconds: 200_000_000)
            if media.isConnected { return true }
        }
        return false
    }

    // MARK: Health

    func checkHealth() {
        guard healthTask == nil else { return }
        if case .reachable = reach {} else { reach = .checking }
        let e = endpoints
        let t = token
        healthTask = Task { [weak self] in
            let result = await ServerAPI.health(e, token: t)
            guard let self else { return }
            self.healthTask = nil
            guard e == self.endpoints else { return }
            self.reach = result
            self.lastHealthCheck = Date()
            switch result {
            case .reachable(let r):
                blog("health", "ok, allowed \(r.allowed), server \(r.version ?? "?")")
            case .unreachable(let why), .wrongService(let why):
                blog("health", why)
            default:
                break
            }
        }
    }

    /// Every 30 s while the app runs; more often while EVO-X1 can't be reached.
    private func startHealthLoop() {
        healthLoop?.cancel()
        healthLoop = Task { [weak self] in
            while !Task.isCancelled {
                let wait: UInt64
                if case .reachable = self?.reach { wait = 30 } else { wait = 10 }
                try? await Task.sleep(nanoseconds: wait * 1_000_000_000)
                guard let self, !Task.isCancelled else { return }
                self.checkHealth()
            }
        }
    }

    func fetchJobs() async -> [Job]? {
        try? await ServerAPI.jobs(endpoints, token: token)
    }
}

/// Sends video and photos on /glasses. Called from the toolkit's camera
/// thread. When the link falls behind it drops frames until the next keyframe,
/// so the picture stays valid and nothing queues without limit.
final class MediaSender: @unchecked Sendable {
    private let link: WebSocketLink
    private let lock = NSLock()
    private var waitingForKeyframe = true
    private let maxInFlight = 20

    init(link: WebSocketLink) { self.link = link }

    func linkOpened() {
        lock.lock(); waitingForKeyframe = true; lock.unlock()
    }

    func sendVideo(_ packet: HEVCPacket) {
        guard link.isOpen else { return }
        lock.lock()
        if waitingForKeyframe && !packet.isKeyframe { lock.unlock(); return }
        if packet.isKeyframe { waitingForKeyframe = false }
        lock.unlock()
        if let params = packet.parameterSets {
            _ = link.sendBinary(frame(kind: 2, keyframe: true, pts: packet.ptsMicros, payload: params),
                                maxInFlight: maxInFlight)
        }
        let sent = link.sendBinary(frame(kind: 1, keyframe: packet.isKeyframe, pts: packet.ptsMicros, payload: packet.data),
                                   maxInFlight: maxInFlight)
        if !sent {
            lock.lock(); waitingForKeyframe = true; lock.unlock()
        }
    }

    /// A JPEG photo (kind 3). Photos are never dropped for being behind.
    func sendPhoto(_ jpeg: Data) {
        let micros = Int64(Date().timeIntervalSince1970 * 1_000_000)
        link.sendBinary(MediaSender.photoFrame(jpeg, pts: micros))
    }

    static func photoFrame(_ jpeg: Data, pts: Int64) -> Data {
        frameData(kind: 3, keyframe: true, pts: pts, payload: jpeg)
    }

    private func frame(kind: UInt8, keyframe: Bool, pts: Int64, payload: Data) -> Data {
        MediaSender.frameData(kind: kind, keyframe: keyframe, pts: pts, payload: payload)
    }

    /// `[kind u8][flags u8][pts µs i64 big-endian][payload]`, see docs/PROTOCOL.md.
    static func frameData(kind: UInt8, keyframe: Bool, pts: Int64, payload: Data) -> Data {
        var d = Data(capacity: 10 + payload.count)
        d.append(kind)
        d.append(keyframe ? 1 : 0)
        var be = pts.bigEndian
        withUnsafeBytes(of: &be) { d.append(contentsOf: $0) }
        d.append(payload)
        return d
    }
}

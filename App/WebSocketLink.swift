import Foundation
import BridgeCore

/// One self-healing WebSocket. Once started it keeps itself connected: it
/// retries with backoff (1, 2, 4, 8, 15, 30 s, with jitter), resets the backoff
/// after a good connect, pings every 15 s and drops a link that stops
/// answering, so a dead connection is noticed within about 25 s.
///
/// All state lives on one private queue. Callbacks arrive on the main queue.
final class WebSocketLink: NSObject, URLSessionWebSocketDelegate, @unchecked Sendable {
    let name: String

    var onStatus: ((LinkStatus) -> Void)?
    /// The link just opened: send hello here.
    var onOpen: (() -> Void)?
    var onEnvelope: ((Envelope) -> Void)?

    private let q: DispatchQueue
    private var session: URLSession!
    private var task: URLSessionWebSocketTask?
    private var generation = 0
    private var wanted = false
    private var url: URL?
    private var headers: [String: String] = [:]
    private var backoff = Backoff()
    private var retryWork: DispatchWorkItem?
    private var openTimeoutWork: DispatchWorkItem?
    private var pingTimer: DispatchSourceTimer?
    private var pingSentAt: Date?
    private var opened = false

    // Read from other threads (the camera thread sends video).
    private let lock = NSLock()
    private var liveTask: URLSessionWebSocketTask?
    private var inFlight = 0

    private let pingEvery: TimeInterval = 15
    private let pongTimeout: TimeInterval = 10
    private let openTimeout: TimeInterval = 12

    init(name: String) {
        self.name = name
        q = DispatchQueue(label: "io.local.glassesbridge.link.\(name)")
        super.init()
        let ops = OperationQueue()
        ops.underlyingQueue = q
        ops.maxConcurrentOperationCount = 1
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 20
        cfg.waitsForConnectivity = false
        session = URLSession(configuration: cfg, delegate: self, delegateQueue: ops)
    }

    var isOpen: Bool { lock.lock(); defer { lock.unlock() }; return liveTask != nil }

    // MARK: Control

    /// Starts (or moves) the link. It stays up until `stop()`.
    func start(url: URL, headers: [String: String]) {
        q.async {
            let moved = self.url != url || self.headers != headers
            self.url = url
            self.headers = headers
            self.wanted = true
            if moved || (self.task == nil) {
                self.backoff.reset()
                self.cancelRetry()
                self.teardown()
                self.connect()
            }
        }
    }

    func stop() {
        q.async {
            self.wanted = false
            self.cancelRetry()
            self.teardown()
            self.setStatus(.off)
        }
    }

    /// Try right now instead of waiting out the backoff (app came to the front,
    /// network changed, person tapped Reconnect). A link that looks open is
    /// pinged so a dead one is found quickly.
    func reconnectNow() {
        q.async {
            guard self.wanted else { return }
            if self.opened {
                self.ping(deadline: 6)
                return
            }
            if self.task != nil { return } // already trying
            self.cancelRetry()
            self.backoff.reset()
            self.connect()
        }
    }

    // MARK: Sending

    func send(_ envelope: Envelope, completion: ((Bool) -> Void)? = nil) {
        let text = envelope.encoded()
        q.async {
            guard self.opened, let t = self.task else { completion?(false); return }
            let gen = self.generation
            t.send(.string(text)) { error in
                self.q.async {
                    if let error, gen == self.generation { self.fail(gen, "send failed: \(error.localizedDescription)") }
                }
                completion?(error == nil)
            }
        }
    }

    /// Sends a binary frame unless more than `maxInFlight` are still on the
    /// way. Returns false when it was dropped. Safe from any thread.
    @discardableResult
    func sendBinary(_ data: Data, maxInFlight: Int = .max) -> Bool {
        lock.lock()
        guard let t = liveTask, inFlight < maxInFlight else { lock.unlock(); return false }
        inFlight += 1
        lock.unlock()
        t.send(.data(data)) { [weak self] error in
            guard let self else { return }
            self.lock.lock(); self.inFlight = max(0, self.inFlight - 1); self.lock.unlock()
            if let error {
                self.q.async {
                    if self.task === t { self.fail(self.generation, "send failed: \(error.localizedDescription)") }
                }
            }
        }
        return true
    }

    // MARK: Internals (on q)

    private func connect() {
        guard wanted, let url else { return }
        generation += 1
        let gen = generation
        var request = URLRequest(url: url)
        request.timeoutInterval = openTimeout
        for (k, v) in headers { request.setValue(v, forHTTPHeaderField: k) }
        let t = session.webSocketTask(with: request)
        t.maximumMessageSize = 16 * 1024 * 1024
        task = t
        opened = false
        setStatus(.connecting)
        t.resume()
        receive(t, gen)
        let w = DispatchWorkItem { [weak self] in
            guard let self, gen == self.generation, !self.opened else { return }
            self.fail(gen, "no answer")
        }
        openTimeoutWork = w
        q.asyncAfter(deadline: .now() + openTimeout, execute: w)
    }

    private func receive(_ t: URLSessionWebSocketTask, _ gen: Int) {
        t.receive { [weak self] result in
            guard let self else { return }
            self.q.async {
                guard gen == self.generation else { return }
                switch result {
                case .success(let message):
                    var data: Data?
                    switch message {
                    case .string(let s): data = Data(s.utf8)
                    case .data(let d): data = d
                    @unknown default: data = nil
                    }
                    if let data, let env = Envelope.decode(data) {
                        DispatchQueue.main.async { self.onEnvelope?(env) }
                    }
                    self.receive(t, gen)
                case .failure(let error):
                    self.fail(gen, self.describe(error, task: t))
                }
            }
        }
    }

    private func fail(_ gen: Int, _ reason: String) {
        guard gen == generation, task != nil else { return }
        blog(name, "dropped: \(reason)")
        teardown()
        guard wanted else { setStatus(.off); return }
        let delay = backoff.next()
        setStatus(.retrying(attempt: backoff.attempt, delay: delay, reason: reason))
        let w = DispatchWorkItem { [weak self] in
            guard let self, self.wanted, self.task == nil else { return }
            self.connect()
        }
        retryWork = w
        q.asyncAfter(deadline: .now() + delay, execute: w)
    }

    private func teardown() {
        openTimeoutWork?.cancel()
        openTimeoutWork = nil
        pingTimer?.cancel()
        pingTimer = nil
        pingSentAt = nil
        generation += 1
        let t = task
        task = nil
        opened = false
        lock.lock(); liveTask = nil; inFlight = 0; lock.unlock()
        t?.cancel(with: .goingAway, reason: nil)
    }

    private func cancelRetry() {
        retryWork?.cancel()
        retryWork = nil
    }

    private func didOpen(_ t: URLSessionWebSocketTask) {
        guard t === task else { return }
        opened = true
        openTimeoutWork?.cancel()
        backoff.reset()
        lock.lock(); liveTask = t; inFlight = 0; lock.unlock()
        blog(name, "connected")
        setStatus(.connected)
        startPinging()
        DispatchQueue.main.async { self.onOpen?() }
    }

    private func startPinging() {
        pingTimer?.cancel()
        let timer = DispatchSource.makeTimerSource(queue: q)
        timer.schedule(deadline: .now() + pingEvery, repeating: pingEvery)
        timer.setEventHandler { [weak self] in
            guard let self, self.opened else { return }
            if let sent = self.pingSentAt, Date().timeIntervalSince(sent) > self.pongTimeout {
                self.fail(self.generation, "no answer to ping")
                return
            }
            self.ping(deadline: nil)
        }
        pingTimer = timer
        timer.resume()
    }

    private func ping(deadline: TimeInterval?) {
        guard opened, let t = task else { return }
        let gen = generation
        if pingSentAt == nil { pingSentAt = Date() }
        t.sendPing { [weak self] error in
            guard let self else { return }
            self.q.async {
                guard gen == self.generation else { return }
                if let error {
                    self.fail(gen, "ping failed: \(error.localizedDescription)")
                } else {
                    self.pingSentAt = nil
                }
            }
        }
        if let deadline {
            q.asyncAfter(deadline: .now() + deadline) { [weak self] in
                guard let self, gen == self.generation, let sent = self.pingSentAt,
                      Date().timeIntervalSince(sent) >= deadline - 0.5 else { return }
                self.fail(gen, "no answer to ping")
            }
        }
    }

    private func setStatus(_ s: LinkStatus) {
        DispatchQueue.main.async { self.onStatus?(s) }
    }

    private func describe(_ error: Error, task t: URLSessionTask) -> String {
        if let http = t.response as? HTTPURLResponse, http.statusCode >= 400 {
            switch http.statusCode {
            case 401, 403: return "not allowed (\(http.statusCode))"
            case 404: return "no such address on the server (404)"
            default: return "server said \(http.statusCode)"
            }
        }
        let ns = error as NSError
        if ns.domain == NSURLErrorDomain {
            switch ns.code {
            case NSURLErrorNotConnectedToInternet: return "no internet"
            case NSURLErrorTimedOut: return "timed out"
            case NSURLErrorCannotFindHost, NSURLErrorDNSLookupFailed: return "name not found (is Tailscale on?)"
            case NSURLErrorCannotConnectToHost: return "refused (is the server running?)"
            case NSURLErrorNetworkConnectionLost: return "connection lost"
            case NSURLErrorSecureConnectionFailed, NSURLErrorServerCertificateUntrusted: return "secure connection failed"
            default: break
            }
        }
        return ns.localizedDescription
    }

    // MARK: URLSessionWebSocketDelegate (called on q)

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                    didOpenWithProtocol protocol: String?) {
        didOpen(webSocketTask)
    }

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                    didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?) {
        guard webSocketTask === task else { return }
        fail(generation, "closed by the server (\(closeCode.rawValue))")
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard task === self.task else { return }
        fail(generation, error.map { describe($0, task: task) } ?? "ended")
    }
}

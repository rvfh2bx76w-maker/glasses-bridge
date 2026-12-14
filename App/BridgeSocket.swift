import Foundation

/// One secure WebSocket to the server (wss over Tailscale).
///
/// Text messages use the envelope `{v, type, id, ts, payload}`. Media goes as
/// binary: `[kind u8][flags u8][pts µs i64 big-endian][payload]`, where kind is
/// 1 = HEVC access unit, 2 = HEVC parameter sets, 3 = JPEG photo, and flag bit 0
/// marks a keyframe. See docs/PROTOCOL.md.
///
/// Safe to call from any thread. Frames are dropped, never queued without
/// limit, when the link is slow; the next keyframe recovers the picture.
final class BridgeSocket: @unchecked Sendable {
    var onState: ((String) -> Void)?
    /// Text envelopes from the server: (type, payload). Called off the main thread.
    var onMessage: ((String, [String: Any]) -> Void)?

    private let lock = NSLock()
    private var task: URLSessionWebSocketTask?
    private var inFlight = 0
    private var waitingForKeyframe = true
    private let maxInFlight = 20
    private let session = URLSession(configuration: .default)

    func connect(url: URL, token: String) {
        disconnect()
        var request = URLRequest(url: url)
        if !token.isEmpty { request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        let t = session.webSocketTask(with: request)
        lock.lock(); task = t; inFlight = 0; waitingForKeyframe = true; lock.unlock()
        t.resume()
        onState?("connecting")
        sendEnvelope(type: "hello", payload: [
            "app": "glasses-bridge-ios",
            "version": Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "?",
            "video": ["codec": "hvc1", "fps": 15] as [String: Any],
        ], onSent: { [weak self] ok in self?.onState?(ok ? "connected" : "failed") })
        receive(on: t)
    }

    func disconnect() {
        lock.lock(); let t = task; task = nil; lock.unlock()
        t?.cancel(with: .goingAway, reason: nil)
        if t != nil { onState?("off") }
    }

    func sendVideo(_ packet: HEVCPacket) {
        lock.lock()
        guard task != nil else { lock.unlock(); return }
        if waitingForKeyframe && !packet.isKeyframe { lock.unlock(); return }
        if inFlight >= maxInFlight {
            // Too far behind: drop until the next keyframe so the picture stays valid.
            waitingForKeyframe = true
            lock.unlock(); return
        }
        if packet.isKeyframe { waitingForKeyframe = false }
        lock.unlock()

        if let params = packet.parameterSets {
            sendBinary(kind: 2, keyframe: true, pts: packet.ptsMicros, payload: params)
        }
        sendBinary(kind: 1, keyframe: packet.isKeyframe, pts: packet.ptsMicros, payload: packet.data)
    }

    func sendPhoto(_ jpeg: Data) {
        let micros = Int64(Date().timeIntervalSince1970 * 1_000_000)
        sendBinary(kind: 3, keyframe: true, pts: micros, payload: jpeg)
    }

    func sendStats(frames: Int, fps: Double, bytesPerSecond: Int) {
        sendEnvelope(type: "stats", payload: ["frames": frames,
                                              "fps": (fps * 10).rounded() / 10,
                                              "bytesPerSecond": bytesPerSecond])
    }

    /// Ask the server to keep the next few seconds of video, stack the frames
    /// to wipe out screen moiré, and read the text. The answer comes back as a
    /// "screen.result" envelope through onMessage.
    func requestScreenCapture(seconds: Double) {
        sendEnvelope(type: "screen.capture", payload: ["seconds": seconds])
    }

    // MARK: Internals

    private func sendBinary(kind: UInt8, keyframe: Bool, pts: Int64, payload: Data) {
        lock.lock(); guard let t = task else { lock.unlock(); return }; inFlight += 1; lock.unlock()
        var header = Data([kind, keyframe ? 1 : 0])
        var be = pts.bigEndian
        header.append(Data(bytes: &be, count: 8))
        t.send(.data(header + payload)) { [weak self] error in
            guard let self else { return }
            self.lock.lock(); self.inFlight -= 1; self.lock.unlock()
            if error != nil { self.fail(t) }
        }
    }

    private func sendEnvelope(type: String, payload: [String: Any], onSent: ((Bool) -> Void)? = nil) {
        lock.lock(); let t = task; lock.unlock()
        guard let t else { return }
        let envelope: [String: Any] = [
            "v": 1, "type": type, "id": UUID().uuidString,
            "ts": Int64(Date().timeIntervalSince1970 * 1000), "payload": payload,
        ]
        guard let json = try? JSONSerialization.data(withJSONObject: envelope),
              let text = String(data: json, encoding: .utf8) else { return }
        t.send(.string(text)) { [weak self] error in
            onSent?(error == nil)
            if error != nil { self?.fail(t) }
        }
    }

    private func receive(on t: URLSessionWebSocketTask) {
        t.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let message):
                if case .string(let text) = message,
                   let data = text.data(using: .utf8),
                   let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                   let type = obj["type"] as? String {
                    self.onMessage?(type, obj["payload"] as? [String: Any] ?? [:])
                }
                self.receive(on: t)
            case .failure:
                self.fail(t)
            }
        }
    }

    private func fail(_ t: URLSessionWebSocketTask) {
        lock.lock()
        let isCurrent = (task === t)
        if isCurrent { task = nil }
        lock.unlock()
        if isCurrent { onState?("dropped") }
    }
}

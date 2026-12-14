import Foundation

/// The second WebSocket, to the conductor on EVO-X1 (`wss://…:8797/control`).
///
/// The video link (BridgeSocket) stays as it was. This one carries the controls:
/// glasses buttons, speech text and photos up; say / chime / listen / capture /
/// stream / state / notify down. Same envelope `{v, type, id, ts, payload}` and
/// the same binary photo frame (kind 3) as the video link. See docs/PROTOCOL.md.
final class ControlSocket: @unchecked Sendable {
    var onState: ((String) -> Void)?
    var onMessage: ((String, [String: Any]) -> Void)?

    private let lock = NSLock()
    private var task: URLSessionWebSocketTask?
    private let session = URLSession(configuration: .default)
    private var pinger: Timer?

    var isOpen: Bool { lock.lock(); defer { lock.unlock() }; return task != nil }

    func connect(url: URL, token: String, hello: [String: Any]) {
        disconnect()
        var request = URLRequest(url: url)
        if !token.isEmpty { request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        let t = session.webSocketTask(with: request)
        lock.lock(); task = t; lock.unlock()
        t.resume()
        onState?("connecting")
        send(type: "hello", payload: hello) { [weak self] ok in self?.onState?(ok ? "connected" : "failed") }
        receive(on: t)
        DispatchQueue.main.async {
            self.pinger?.invalidate()
            self.pinger = Timer.scheduledTimer(withTimeInterval: 20, repeats: true) { [weak self] _ in
                self?.send(type: "ping", payload: [:])
            }
        }
    }

    func disconnect() {
        lock.lock(); let t = task; task = nil; lock.unlock()
        DispatchQueue.main.async { self.pinger?.invalidate(); self.pinger = nil }
        t?.cancel(with: .goingAway, reason: nil)
        if t != nil { onState?("off") }
    }

    func send(type: String, payload: [String: Any], onSent: ((Bool) -> Void)? = nil) {
        lock.lock(); let t = task; lock.unlock()
        guard let t else { onSent?(false); return }
        let envelope: [String: Any] = [
            "v": 1, "type": type, "id": UUID().uuidString,
            "ts": Int64(Date().timeIntervalSince1970 * 1000), "payload": payload,
        ]
        guard let json = try? JSONSerialization.data(withJSONObject: envelope),
              let text = String(data: json, encoding: .utf8) else { onSent?(false); return }
        t.send(.string(text)) { [weak self] error in
            onSent?(error == nil)
            if error != nil { self?.fail(t) }
        }
    }

    /// A glasses photo, as the same binary frame the video link uses (kind 3).
    func sendPhoto(_ jpeg: Data) {
        lock.lock(); let t = task; lock.unlock()
        guard let t else { return }
        var header = Data([3, 1])
        var be = Int64(Date().timeIntervalSince1970 * 1_000_000).bigEndian
        header.append(Data(bytes: &be, count: 8))
        t.send(.data(header + jpeg)) { [weak self] error in
            if error != nil { self?.fail(t) }
        }
    }

    private func receive(on t: URLSessionWebSocketTask) {
        t.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let message):
                var data: Data?
                switch message {
                case .string(let s): data = s.data(using: .utf8)
                case .data(let d): data = d
                @unknown default: data = nil
                }
                if let data,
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

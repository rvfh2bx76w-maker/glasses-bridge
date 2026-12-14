import Foundation

/// The text message wrapper on both links: `{v, type, id, ts, payload}`.
/// See docs/PROTOCOL.md.
public struct Envelope: Equatable, Sendable {
    public var v: Int
    public var type: String
    public var id: String
    /// Milliseconds since 1970.
    public var ts: Int64
    public var payload: [String: JSONValue]

    public init(type: String, payload: [String: JSONValue] = [:], id: String = UUID().uuidString,
                ts: Int64 = Envelope.nowMillis(), v: Int = 1) {
        self.v = v
        self.type = type
        self.id = id
        self.ts = ts
        self.payload = payload
    }

    public static func nowMillis(_ date: Date = Date()) -> Int64 {
        Int64((date.timeIntervalSince1970 * 1000).rounded())
    }

    /// The JSON text to send.
    public func encoded() -> String {
        let obj: JSONValue = .object([
            "v": .number(Double(v)),
            "type": .string(type),
            "id": .string(id),
            "ts": .number(Double(ts)),
            "payload": .object(payload),
        ])
        let enc = JSONEncoder()
        enc.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        guard let data = try? enc.encode(obj), let s = String(data: data, encoding: .utf8) else { return "{}" }
        return s
    }

    /// Reads a message from the server. Lenient: a missing v, id, ts or payload
    /// gets a default, but a message without a type is not a message.
    public static func decode(_ text: String) -> Envelope? {
        guard let data = text.data(using: .utf8) else { return nil }
        return decode(data)
    }

    public static func decode(_ data: Data) -> Envelope? {
        guard let obj = JSONValue.parse(data)?.objectValue,
              let type = obj.string("type"), !type.isEmpty else { return nil }
        let ts: Int64 = obj.double("ts").map { Int64($0) } ?? 0
        return Envelope(type: type,
                        payload: obj.object("payload") ?? [:],
                        id: obj.string("id") ?? "",
                        ts: ts,
                        v: obj.int("v") ?? 1)
    }
}

/// What the server says right after the phone's hello on /control.
public struct ServerWelcome: Equatable, Sendable {
    public struct Module: Equatable, Sendable, Identifiable, Codable {
        public var id: String
        public var title: String
        public init(id: String, title: String) { self.id = id; self.title = title }
    }

    public var serverVersion: String
    public var modules: [Module]
    public var features: [String]

    public init(serverVersion: String, modules: [Module], features: [String]) {
        self.serverVersion = serverVersion
        self.modules = modules
        self.features = features
    }

    public init(payload p: [String: JSONValue]) {
        serverVersion = p.string("server_version") ?? "?"
        modules = (p.array("modules") ?? []).compactMap { m in
            guard let o = m.objectValue, let id = o.string("id") else { return nil }
            return Module(id: id, title: o.string("title") ?? id)
        }
        features = (p.array("features") ?? []).compactMap { $0.stringValue }
    }

    public func has(_ feature: String) -> Bool { features.contains(feature) }
}

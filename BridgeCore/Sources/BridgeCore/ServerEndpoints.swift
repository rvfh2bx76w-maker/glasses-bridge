import Foundation

/// Every server address comes from one setting: the host (name and port).
/// wss://HOST/glasses (media), wss://HOST/control (commands), wss://HOST/live (Gemini Live voice),
/// https://HOST/health, https://HOST/jobs.json and https://HOST/<image path>.
public struct ServerEndpoints: Equatable, Sendable {
    public static let defaultHost = "evo-x1.taild0def2.ts.net:8796"
    /// The old controls port. The server now serves everything on one port.
    public static let retiredControlPort = 8797
    public static let currentPort = 8796

    /// Normalized: lower case, no scheme, no path, for example "evo-x1.example.ts.net:8796".
    public let host: String

    public init?(host raw: String) {
        guard let h = ServerEndpoints.normalize(raw) else { return nil }
        host = h
    }

    public static var `default`: ServerEndpoints { ServerEndpoints(host: defaultHost)! }

    public var media: URL { URL(string: "wss://\(host)/glasses")! }
    public var control: URL { URL(string: "wss://\(host)/control")! }
    public var live: URL { URL(string: "wss://\(host)/live")! }
    public var health: URL { URL(string: "https://\(host)/health")! }
    public var base: URL { URL(string: "https://\(host)")! }

    /// list-it's own panel on the same machine: photos from the phone camera,
    /// the keyboard's dictation, and piles of items. Same host name, its own port.
    public static let listItPort = 8795
    public var listIt: URL {
        var c = URLComponents()
        c.scheme = "https"
        c.host = URLComponents(string: "https://\(host)")?.host ?? host
        c.port = ServerEndpoints.listItPort
        c.path = "/"
        return c.url!
    }

    public func jobs(limit: Int = 50) -> URL {
        URL(string: "https://\(host)/jobs.json?limit=\(max(1, limit))")!
    }

    /// A server path such as "/jobs/abc/photo-1.jpg" as a full https address on
    /// this host. A full address is accepted only when it points at this host,
    /// so a message can never send the app to fetch from somewhere else.
    public func resource(_ path: String) -> URL? {
        let p = path.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !p.isEmpty else { return nil }
        if p.lowercased().hasPrefix("http://") || p.lowercased().hasPrefix("https://") {
            guard let u = URLComponents(string: p), let h = u.host?.lowercased() else { return nil }
            let withPort = u.port.map { "\(h):\($0)" } ?? h
            guard withPort == host, u.scheme?.lowercased() == "https" else { return nil }
            return u.url
        }
        guard !p.contains("..") else { return nil }
        let rel = p.hasPrefix("/") ? p : "/" + p
        return URL(string: "https://\(host)\(rel)")
    }

    /// Turns whatever was typed ("wss://Evo-X1.ts.net:8796/glasses ", "evo-x1:8796")
    /// into "evo-x1.ts.net:8796". Nil when it can't be a host.
    public static func normalize(_ raw: String) -> String? {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        for scheme in ["wss://", "ws://", "https://", "http://"] where s.hasPrefix(scheme) {
            s.removeFirst(scheme.count)
            break
        }
        if let cut = s.firstIndex(where: { $0 == "/" || $0 == "?" || $0 == "#" }) {
            s = String(s[..<cut])
        }
        guard !s.isEmpty, !s.contains("@"), !s.contains(" ") else { return nil }
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyz0123456789.-:[]")
        guard s.unicodeScalars.allSatisfy({ allowed.contains($0) }) else { return nil }
        guard let comps = URLComponents(string: "https://\(s)"), let host = comps.host, !host.isEmpty else {
            return nil
        }
        if host.hasPrefix(".") || host.hasSuffix(".") || host.hasPrefix("-") { return nil }
        if let port = comps.port {
            guard (1...65_535).contains(port) else { return nil }
        } else if s.hasSuffix(":") {
            return nil
        }
        return s
    }

    /// Builds the host setting from the two addresses older builds stored
    /// (serverURL for /glasses, controlURL for /control on the retired 8797).
    /// Nil when neither holds a usable host, so the default is used.
    public static func migrate(serverURL: String?, controlURL: String?) -> String? {
        if let s = serverURL, let h = normalize(s) { return h }
        if let c = controlURL, let h = normalize(c) {
            let suffix = ":\(retiredControlPort)"
            if h.hasSuffix(suffix) {
                return String(h.dropLast(suffix.count)) + ":\(currentPort)"
            }
            return h
        }
        return nil
    }
}

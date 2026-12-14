import Foundation

/// GET https://HOST/health. Read leniently: a missing field is nil, never a failure.
public struct HealthReport: Equatable, Sendable {
    public var ok: Bool
    public var allowed: Bool
    public var service: String?
    public var version: String?
    public var uptimeSeconds: Double?
    public var phoneMedia: Bool?
    public var phoneControl: Bool?
    public var videoStreaming: Bool?
    public var lastFrameAgeSeconds: Double?
    public var modules: [String: Bool]
    public var ffmpeg: Bool?
    public var diskFreeGB: Double?

    public init(ok: Bool, allowed: Bool, service: String? = nil, version: String? = nil,
                uptimeSeconds: Double? = nil, phoneMedia: Bool? = nil, phoneControl: Bool? = nil,
                videoStreaming: Bool? = nil, lastFrameAgeSeconds: Double? = nil,
                modules: [String: Bool] = [:], ffmpeg: Bool? = nil, diskFreeGB: Double? = nil) {
        self.ok = ok
        self.allowed = allowed
        self.service = service
        self.version = version
        self.uptimeSeconds = uptimeSeconds
        self.phoneMedia = phoneMedia
        self.phoneControl = phoneControl
        self.videoStreaming = videoStreaming
        self.lastFrameAgeSeconds = lastFrameAgeSeconds
        self.modules = modules
        self.ffmpeg = ffmpeg
        self.diskFreeGB = diskFreeGB
    }

    public static func parse(_ data: Data) -> HealthReport? {
        guard let o = JSONValue.parse(data)?.objectValue, o["ok"] != nil || o["service"] != nil else { return nil }
        var r = HealthReport(ok: o.bool("ok") ?? false, allowed: o.bool("allowed") ?? false)
        r.service = o.string("service")
        r.version = o.string("version")
        r.uptimeSeconds = o.double("uptime_s")
        if let p = o.object("phone") {
            r.phoneMedia = p.bool("media")
            r.phoneControl = p.bool("control")
        }
        if let v = o.object("video") {
            r.videoStreaming = v.bool("streaming")
            r.lastFrameAgeSeconds = v.double("last_frame_age_s")
        }
        if let m = o.object("modules") {
            for (k, v) in m { r.modules[k] = v.boolValue ?? false }
        }
        if let c = o.object("checks") {
            r.ffmpeg = c.bool("ffmpeg")
            r.diskFreeGB = c.double("disk_free_gb")
        }
        return r
    }

    /// Plain-words problems the server itself reports (missing ffmpeg, low disk).
    public var serverWarnings: [String] {
        var out: [String] = []
        if ffmpeg == false { out.append("ffmpeg is missing on EVO-X1, so videos won't be saved as MP4.") }
        if let gb = diskFreeGB, gb < 5 { out.append(String(format: "EVO-X1 is low on disk space (%.1f GB free).", gb)) }
        return out
    }
}

/// What the app knows about reaching the server.
public enum ServerReach: Equatable, Sendable {
    case unknown
    case checking
    /// Network failure: EVO-X1 can't be reached (Tailscale off, EVO-X1 asleep).
    case unreachable(String)
    /// It answered, but not with a health report (wrong host or port).
    case wrongService(String)
    case reachable(HealthReport)

    public var report: HealthReport? {
        if case .reachable(let r) = self { return r }
        return nil
    }
}

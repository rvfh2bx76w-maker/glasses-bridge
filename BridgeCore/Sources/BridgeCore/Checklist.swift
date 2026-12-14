import Foundation

/// The setup checklist, worked out from plain facts the app gathers. Pure, so
/// every combination is tested without a phone or glasses.
public enum PermissionState: Equatable, Sendable {
    case unknown
    case granted
    case denied
    case notAsked
    /// Can't be checked right now (for example, the glasses aren't connected).
    case cannotCheck(String)
}

public enum Registration: Equatable, Sendable {
    case unknown
    /// Meta AI isn't installed, or the toolkit isn't available.
    case unavailable
    case notRegistered
    case registering
    case registered
}

public struct GlassesFacts: Equatable, Sendable {
    public var seen: Int
    public var connected: Bool
    public var name: String?
    public var firmwareUpdateNeeded: Bool
    public var appUpdateNeeded: Bool
    public var batteryPercent: Int?
    public var worn: Bool?

    public init(seen: Int = 0, connected: Bool = false, name: String? = nil, firmwareUpdateNeeded: Bool = false,
                appUpdateNeeded: Bool = false, batteryPercent: Int? = nil, worn: Bool? = nil) {
        self.seen = seen
        self.connected = connected
        self.name = name
        self.firmwareUpdateNeeded = firmwareUpdateNeeded
        self.appUpdateNeeded = appUpdateNeeded
        self.batteryPercent = batteryPercent
        self.worn = worn
    }
}

public struct SetupFacts: Equatable, Sendable {
    public var registration: Registration
    public var glasses: GlassesFacts
    public var camera: PermissionState
    public var glassesMic: PermissionState
    public var phoneSpeech: PermissionState
    public var notifications: PermissionState
    public var server: ServerReach
    public var control: LinkStatus
    public var media: LinkStatus
    public var host: String
    /// When this copy's signing runs out (free Apple ID: 7 days after the
    /// import). nil when the app has no provisioning profile to read.
    public var signingExpires: Date?
    /// The time the facts were gathered, so the checklist stays pure.
    public var now: Date

    public init(registration: Registration = .unknown, glasses: GlassesFacts = GlassesFacts(),
                camera: PermissionState = .unknown, glassesMic: PermissionState = .unknown,
                phoneSpeech: PermissionState = .unknown, notifications: PermissionState = .unknown,
                server: ServerReach = .unknown, control: LinkStatus = .off, media: LinkStatus = .off,
                host: String = ServerEndpoints.defaultHost, signingExpires: Date? = nil,
                now: Date = Date(timeIntervalSince1970: 0)) {
        self.registration = registration
        self.glasses = glasses
        self.camera = camera
        self.glassesMic = glassesMic
        self.phoneSpeech = phoneSpeech
        self.notifications = notifications
        self.server = server
        self.control = control
        self.media = media
        self.host = host
        self.signingExpires = signingExpires
        self.now = now
    }
}

public enum RowStatus: String, Equatable, Sendable {
    case ok
    case problem
    /// Works, but something is worth knowing (for example, notifications off).
    case warning
    case checking
    /// Can't be judged until a row above it is fixed.
    case waiting
}

public enum SetupAction: String, Equatable, Sendable {
    case registerWithMetaAI
    case openFirmwareUpdate
    case openGlassesAppUpdate
    case requestCamera
    case requestGlassesMic
    case requestPhoneSpeech
    case requestNotifications
    case openSettings
    case checkServer
    case openTailscale
    case reconnect
}

public enum RowID: String, CaseIterable, Sendable {
    case metaAI, glasses, camera, glassesMic, phoneSpeech, notifications, server, tailscale, control, media, signing
}

public struct ChecklistRow: Equatable, Sendable, Identifiable {
    public var id: RowID
    public var title: String
    public var status: RowStatus
    /// What is true right now, in plain words.
    public var detail: String
    /// What to do about it, when something is wrong.
    public var fix: String?
    public var action: SetupAction?
    public var actionTitle: String?

    public init(id: RowID, title: String, status: RowStatus, detail: String, fix: String? = nil,
                action: SetupAction? = nil, actionTitle: String? = nil) {
        self.id = id
        self.title = title
        self.status = status
        self.detail = detail
        self.fix = fix
        self.action = action
        self.actionTitle = actionTitle
    }
}

public enum Checklist {
    public static func rows(_ f: SetupFacts) -> [ChecklistRow] {
        [metaAI(f), glasses(f), camera(f), glassesMic(f), phoneSpeech(f), notifications(f),
         server(f), tailscale(f), link(f, id: .control), link(f, id: .media), signing(f)]
    }

    /// Hands-free works: registered, glasses connected, server allowed, controls linked.
    public static func isReady(_ f: SetupFacts) -> Bool {
        let needed: Set<RowID> = [.metaAI, .glasses, .server, .tailscale, .control]
        return rows(f).filter { needed.contains($0.id) }.allSatisfy { $0.status == .ok || $0.status == .warning }
    }

    /// Rows that need the person (problems first, then warnings).
    public static func attention(_ rows: [ChecklistRow]) -> [ChecklistRow] {
        rows.filter { $0.status == .problem } + rows.filter { $0.status == .warning }
    }

    public static func summary(_ f: SetupFacts) -> String {
        let r = rows(f)
        let problems = r.filter { $0.status == .problem }.count
        if isReady(f) {
            return problems == 0 ? "All set. Double-tap the glasses to start." : "Ready, with \(problems) thing\(problems == 1 ? "" : "s") to fix."
        }
        if problems == 0 { return "Checking…" }
        return "\(problems) thing\(problems == 1 ? " needs" : "s need") fixing."
    }

    // MARK: Rows

    static func metaAI(_ f: SetupFacts) -> ChecklistRow {
        let t = "Meta AI registration"
        switch f.registration {
        case .registered:
            return ChecklistRow(id: .metaAI, title: t, status: .ok, detail: "This app is approved in Meta AI.")
        case .registering:
            return ChecklistRow(id: .metaAI, title: t, status: .checking, detail: "Waiting for you to approve it in Meta AI.",
                                fix: "Approve Glasses Bridge in the Meta AI app, then come back.",
                                action: .registerWithMetaAI, actionTitle: "Open Meta AI")
        case .notRegistered:
            return ChecklistRow(id: .metaAI, title: t, status: .problem, detail: "Not approved in Meta AI yet.",
                                fix: "Tap Connect, approve Glasses Bridge in Meta AI, and you'll come straight back.",
                                action: .registerWithMetaAI, actionTitle: "Connect")
        case .unavailable:
            return ChecklistRow(id: .metaAI, title: t, status: .problem, detail: "Meta AI isn't ready on this iPhone.",
                                fix: "Install Meta AI, sign in, and turn on Developer Mode for the Wearables toolkit.",
                                action: .registerWithMetaAI, actionTitle: "Try again")
        case .unknown:
            return ChecklistRow(id: .metaAI, title: t, status: .checking, detail: "Checking with Meta AI…")
        }
    }

    static func glasses(_ f: SetupFacts) -> ChecklistRow {
        let t = "Glasses connected"
        guard f.registration == .registered else {
            return ChecklistRow(id: .glasses, title: t, status: .waiting, detail: "Connect Meta AI first.")
        }
        let g = f.glasses
        let name = g.name ?? "Your glasses"
        if g.firmwareUpdateNeeded {
            return ChecklistRow(id: .glasses, title: t, status: .problem, detail: "\(name) need a software update.",
                                fix: "Update the glasses in Meta AI, then come back.",
                                action: .openFirmwareUpdate, actionTitle: "Update glasses")
        }
        if g.appUpdateNeeded {
            return ChecklistRow(id: .glasses, title: t, status: .problem, detail: "The toolkit on the glasses needs an update.",
                                fix: "Update it from Meta AI, then come back.",
                                action: .openGlassesAppUpdate, actionTitle: "Update")
        }
        if g.connected {
            var bits = ["\(name) are connected"]
            if let b = g.batteryPercent { bits.append("battery \(b)%") }
            if g.worn == false { bits.append("not being worn") }
            return ChecklistRow(id: .glasses, title: t, status: .ok, detail: bits.joined(separator: ", ") + ".")
        }
        if g.seen > 0 {
            return ChecklistRow(id: .glasses, title: t, status: .problem, detail: "\(name) are paired but not connected.",
                                fix: "Put the glasses on and open the hinges. Check Meta AI shows them connected.")
        }
        return ChecklistRow(id: .glasses, title: t, status: .problem, detail: "No glasses found.",
                            fix: "Turn the glasses on, open the hinges, and make sure Meta AI shows them connected.")
    }

    static func permissionRow(_ id: RowID, _ title: String, _ p: PermissionState, okText: String,
                              askFix: String, deniedFix: String, ask: SetupAction, deniedAction: SetupAction,
                              optional: Bool = false) -> ChecklistRow {
        switch p {
        case .granted:
            return ChecklistRow(id: id, title: title, status: .ok, detail: okText)
        case .notAsked:
            return ChecklistRow(id: id, title: title, status: optional ? .warning : .problem, detail: "Not allowed yet.",
                                fix: askFix, action: ask, actionTitle: "Allow")
        case .denied:
            return ChecklistRow(id: id, title: title, status: optional ? .warning : .problem, detail: "Turned off.",
                                fix: deniedFix, action: deniedAction,
                                actionTitle: deniedAction == .openSettings ? "Open Settings" : "Allow")
        case .cannotCheck(let why):
            return ChecklistRow(id: id, title: title, status: .waiting, detail: why)
        case .unknown:
            return ChecklistRow(id: id, title: title, status: .checking, detail: "Checking…")
        }
    }

    static func camera(_ f: SetupFacts) -> ChecklistRow {
        permissionRow(.camera, "Glasses camera", f.camera,
                      okText: "The app may use the glasses camera.",
                      askFix: "Allow the camera in Meta AI so the app can take photos and read screens.",
                      deniedFix: "Allow the camera for Glasses Bridge in Meta AI.",
                      ask: .requestCamera, deniedAction: .requestCamera)
    }

    static func glassesMic(_ f: SetupFacts) -> ChecklistRow {
        permissionRow(.glassesMic, "Glasses microphone", f.glassesMic,
                      okText: "The glasses can hear you for this app.",
                      askFix: "Allow the microphone in Meta AI so the glasses can hear your commands.",
                      deniedFix: "Allow the microphone for Glasses Bridge in Meta AI.",
                      ask: .requestGlassesMic, deniedAction: .requestGlassesMic)
    }

    static func phoneSpeech(_ f: SetupFacts) -> ChecklistRow {
        permissionRow(.phoneSpeech, "iPhone speech recognition", f.phoneSpeech,
                      okText: "The iPhone can turn speech into text when the glasses can't.",
                      askFix: "Allow speech recognition and the microphone. It's the backup when the glasses' own speech isn't available.",
                      deniedFix: "Turn on Speech Recognition and Microphone for Glasses Bridge in iPhone Settings.",
                      ask: .requestPhoneSpeech, deniedAction: .openSettings, optional: f.glassesMic == .granted)
    }

    static func notifications(_ f: SetupFacts) -> ChecklistRow {
        permissionRow(.notifications, "Notifications", f.notifications,
                      okText: "You'll get a notification when a job needs you and the app is in the background.",
                      askFix: "Allow notifications so problems and results reach you when the app isn't open.",
                      deniedFix: "Turn on notifications for Glasses Bridge in iPhone Settings.",
                      ask: .requestNotifications, deniedAction: .openSettings, optional: true)
    }

    static func server(_ f: SetupFacts) -> ChecklistRow {
        let t = "EVO-X1 reachable"
        switch f.server {
        case .reachable(let r):
            var detail = "EVO-X1 answered" + (r.version.map { " (server \($0))" } ?? "") + "."
            let warnings = r.serverWarnings
            if !warnings.isEmpty { detail += " " + warnings.joined(separator: " ") }
            return ChecklistRow(id: .server, title: t, status: warnings.isEmpty ? .ok : .warning, detail: detail)
        case .unreachable(let why):
            return ChecklistRow(id: .server, title: t, status: .problem,
                                detail: "Can't reach EVO-X1 at \(f.host). \(why)",
                                fix: "Turn on Tailscale on this iPhone and make sure EVO-X1 is awake.",
                                action: .openTailscale, actionTitle: "Open Tailscale")
        case .wrongService(let why):
            return ChecklistRow(id: .server, title: t, status: .problem,
                                detail: "Something answered at \(f.host), but it isn't Glasses Bridge. \(why)",
                                fix: "Check the server address in Settings. It should be the name and port of EVO-X1, like \(ServerEndpoints.defaultHost).",
                                action: .checkServer, actionTitle: "Check again")
        case .checking:
            return ChecklistRow(id: .server, title: t, status: .checking, detail: "Checking \(f.host)…")
        case .unknown:
            return ChecklistRow(id: .server, title: t, status: .checking, detail: "Not checked yet.",
                                action: .checkServer, actionTitle: "Check")
        }
    }

    static func tailscale(_ f: SetupFacts) -> ChecklistRow {
        let t = "Tailscale login allowed"
        guard let r = f.server.report else {
            return ChecklistRow(id: .tailscale, title: t, status: .waiting, detail: "Needs EVO-X1 to answer first.")
        }
        if r.allowed {
            return ChecklistRow(id: .tailscale, title: t, status: .ok, detail: "EVO-X1 lets this iPhone's Tailscale login in.")
        }
        return ChecklistRow(id: .tailscale, title: t, status: .problem,
                            detail: "EVO-X1 answered, but this iPhone's Tailscale login isn't on its allowed list.",
                            fix: "Sign this iPhone into your own Tailscale account, or add the login to the server's allowed list on EVO-X1.",
                            action: .openTailscale, actionTitle: "Open Tailscale")
    }

    static func link(_ f: SetupFacts, id: RowID) -> ChecklistRow {
        let isControl = id == .control
        let t = isControl ? "Control link" : "Media link"
        let what = isControl ? "commands, speech and spoken replies" : "video and photos"
        let status = isControl ? f.control : f.media
        if case .reachable(let r) = f.server, !r.allowed {
            return ChecklistRow(id: id, title: t, status: .waiting, detail: "Needs the Tailscale login allowed first.")
        }
        if case .unreachable = f.server, !status.isConnected {
            return ChecklistRow(id: id, title: t, status: .waiting, detail: "Needs EVO-X1 reachable first.")
        }
        switch status {
        case .connected:
            return ChecklistRow(id: id, title: t, status: .ok, detail: "Connected. Carries \(what).")
        case .connecting:
            return ChecklistRow(id: id, title: t, status: .checking, detail: "Connecting…")
        case .retrying(let attempt, let delay, let reason):
            return ChecklistRow(id: id, title: t, status: .problem,
                                detail: "Dropped\(reason.isEmpty ? "" : " (\(reason))"). Trying again in \(Int(delay.rounded(.up))) s (try \(attempt)).",
                                fix: "It reconnects by itself. Tap to try right now.",
                                action: .reconnect, actionTitle: "Reconnect now")
        case .off:
            return ChecklistRow(id: id, title: t, status: .problem, detail: "Not connected.",
                                action: .reconnect, actionTitle: "Connect")
        }
    }

    static func signing(_ f: SetupFacts) -> ChecklistRow {
        let t = "App signing"
        let renew = "Plug the iPhone into Helios, open iloader and import Glasses Bridge again. That gives it another 7 days."
        guard let end = f.signingExpires else {
            return ChecklistRow(id: .signing, title: t, status: .ok, detail: "This copy has no expiry date to check.")
        }
        let when = signingDate(end)
        let left = end.timeIntervalSince(f.now)
        if left <= 0 {
            return ChecklistRow(id: .signing, title: t, status: .problem, detail: "The signing ran out \(when).",
                                fix: renew)
        }
        // Same 36-hour line the glasses use for their spoken warning.
        if left < 36 * 3_600 {
            let day = left < 12 * 3_600 ? "today" : "tomorrow"
            return ChecklistRow(id: .signing, title: t, status: .warning,
                                detail: "The app stops opening \(day), \(when).", fix: renew)
        }
        return ChecklistRow(id: .signing, title: t, status: .ok,
                            detail: "Signed until \(when). You'll get a reminder the day before.")
    }

    static func signingDate(_ d: Date) -> String {
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.dateFormat = "EEEE MMM d 'at' h:mm a"
        return fmt.string(from: d)
    }
}

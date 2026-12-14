import Foundation
import Combine
import UIKit
import UserNotifications
import BridgeCore

/// Gathers the facts for the setup checklist and runs each row's fix.
/// The rules for what each fact means live in BridgeCore's `Checklist`.
@MainActor
final class SetupModel: ObservableObject {
    @Published private(set) var facts = SetupFacts()
    @Published private(set) var rows: [ChecklistRow] = []
    @Published private(set) var ready = false
    @Published private(set) var summary = "Checking…"
    @Published private(set) var busyRow: RowID?

    private weak var app: AppModel?
    private var bag: Set<AnyCancellable> = []
    private var camera: PermissionState = .unknown
    private var glassesMic: PermissionState = .unknown
    private var phoneSpeech: PermissionState = .unknown
    private var notifications: PermissionState = .unknown
    private var refreshTask: Task<Void, Never>?
    /// When this copy's signing runs out; read once from the embedded profile.
    static let signingExpires: Date? = {
        guard let url = Bundle.main.url(forResource: "embedded", withExtension: "mobileprovision"),
              let data = try? Data(contentsOf: url) else { return nil }
        return Signing.expiry(profile: data)
    }()

    func bind(_ app: AppModel) {
        self.app = app
        let glassesChanged = app.glasses.objectWillChange.map { _ in () }
        let linksChanged = app.connection.objectWillChange.map { _ in () }
        glassesChanged.merge(with: linksChanged)
            .debounce(for: .milliseconds(250), scheduler: RunLoop.main)
            .sink { [weak self] in self?.recompute() }
            .store(in: &bag)
        recompute()
        refreshSoon()
        scheduleSigningReminder()
    }

    /// A notification the day before the signing runs out, so the app never
    /// just stops opening. Replaced on every launch (a new import moves the date).
    private func scheduleSigningReminder() {
        let center = UNUserNotificationCenter.current()
        let id = "signing-expiry"
        center.removePendingNotificationRequests(withIdentifiers: [id])
        guard let end = Self.signingExpires, let at = Signing.reminderDate(expires: end, now: Date()) else { return }
        let content = UNMutableNotificationContent()
        content.title = "Glasses Bridge stops opening tomorrow"
        content.body = "Plug the iPhone into Helios and import it again in iloader."
        content.sound = .default
        let parts = Calendar.current.dateComponents([.year, .month, .day, .hour, .minute], from: at)
        let trigger = UNCalendarNotificationTrigger(dateMatching: parts, repeats: false)
        center.add(UNNotificationRequest(identifier: id, content: content, trigger: trigger))
    }

    /// Checks the permissions again (they can change in Settings or Meta AI at any time).
    func refreshSoon() {
        refreshTask?.cancel()
        refreshTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 300_000_000)
            guard let self, !Task.isCancelled else { return }
            await self.refresh()
        }
    }

    func refresh() async {
        guard let app else { return }
        camera = await app.glasses.permission(.camera)
        glassesMic = await app.glasses.permission(.microphone)
        phoneSpeech = app.voice.phoneSpeechPermission()
        let settings = await UNUserNotificationCenter.current().notificationSettings()
        switch settings.authorizationStatus {
        case .authorized, .provisional, .ephemeral: notifications = .granted
        case .denied: notifications = .denied
        case .notDetermined: notifications = .notAsked
        @unknown default: notifications = .unknown
        }
        recompute()
    }

    func recompute() {
        guard let app else { return }
        let g = app.glasses
        let c = app.connection
        var f = SetupFacts()
        f.registration = g.registration
        f.glasses = GlassesFacts(seen: g.deviceCount, connected: g.glassesReady,
                                 name: g.glassesName, firmwareUpdateNeeded: g.needsFirmwareUpdate,
                                 appUpdateNeeded: g.needsGlassesAppUpdate, batteryPercent: g.battery, worn: g.worn)
        f.camera = g.glassesReady ? camera : (camera == .granted ? .granted : .cannotCheck("Connect the glasses to check."))
        f.glassesMic = g.glassesReady ? glassesMic : (glassesMic == .granted ? .granted : .cannotCheck("Connect the glasses to check."))
        f.phoneSpeech = phoneSpeech
        f.notifications = notifications
        f.server = c.reach
        f.control = c.control
        f.media = c.media
        f.host = c.endpoints.host
        f.signingExpires = Self.signingExpires
        // Whole minutes, so the checklist doesn't redraw on every tick.
        f.now = Date(timeIntervalSince1970: (Date().timeIntervalSince1970 / 60).rounded(.down) * 60)
        guard f != facts || rows.isEmpty else { return }
        facts = f
        rows = Checklist.rows(f)
        ready = Checklist.isReady(f)
        summary = Checklist.summary(f)
    }

    func perform(_ row: ChecklistRow) async {
        guard let action = row.action, let app else { return }
        busyRow = row.id
        defer { busyRow = nil }
        switch action {
        case .registerWithMetaAI:
            app.glasses.register()
        case .openFirmwareUpdate:
            app.glasses.openFirmwareUpdate()
        case .openGlassesAppUpdate:
            app.glasses.openGlassesAppUpdate()
        case .requestCamera:
            await app.glasses.ensurePermission(.camera)
        case .requestGlassesMic:
            if await app.glasses.ensurePermission(.microphone) { await app.voice.arm("microphone allowed") }
        case .requestPhoneSpeech:
            _ = await app.voice.phoneSpeechAllowed(ask: true)
            await app.voice.refreshEars()
        case .requestNotifications:
            _ = try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])
        case .openSettings:
            if let url = URL(string: UIApplication.openSettingsURLString) { await UIApplication.shared.open(url) }
        case .checkServer:
            app.connection.checkHealth()
        case .openTailscale:
            let opened: Bool
            if let url = URL(string: "tailscale://") { opened = await UIApplication.shared.open(url) } else { opened = false }
            if !opened { app.connection.checkHealth() }
        case .reconnect:
            app.connection.reconnectNow()
        }
        await refresh()
    }
}

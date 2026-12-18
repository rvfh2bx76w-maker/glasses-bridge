import SwiftUI
import UserNotifications
import MWDATCore

@main
struct GlassesBridgeApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @StateObject private var app = AppModel.shared
    @Environment(\.scenePhase) private var scenePhase

    init() {
        // The Meta toolkit must be configured before anything else touches it.
        AppModel.configureToolkit()
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(app)
                .environmentObject(app.glasses)
                .environmentObject(app.voice)
                .environmentObject(app.live)
                .environmentObject(app.connection)
                .environmentObject(app.jobs)
                .environmentObject(app.setup)
                .environmentObject(app.log)
                .onAppear { app.start() }
                .onChange(of: scenePhase) { _, phase in
                    if phase == .active { app.becameActive() }
                }
                .onOpenURL { url in
                    // glassesbridge://wake and friends come from Shortcuts and links;
                    // anything else is Meta AI sending you back after you approve the app.
                    if app.handle(url: url) { return }
                    Task { _ = try? await Wearables.shared.handleUrl(url) }
                }
        }
    }
}

final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    /// Show the conductor's notifications even when the app is open (it only
    /// sends those that must not be missed while the app is in front).
    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .sound, .list])
    }

    /// Tapping a notification opens the app on the Now tab.
    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        UserDefaults.standard.set("now", forKey: "selectedTab")
        completionHandler()
    }
}

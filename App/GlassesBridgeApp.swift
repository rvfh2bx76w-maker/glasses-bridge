import SwiftUI
import MWDATCore

@main
struct GlassesBridgeApp: App {
    @StateObject private var glasses = GlassesModel()

    init() {
        // Configure the Meta toolkit once, before anything else touches it.
        // A failure here means the MWDAT block in Info.plist is wrong.
        do { try Wearables.configure() } catch { NSLog("[bridge] DAT configure failed: \(error)") }
    }

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(glasses)
                .onAppear { glasses.start() }
                .onOpenURL { url in
                    // Meta AI sends you back here after you approve the app.
                    Task { _ = try? await Wearables.shared.handleUrl(url) }
                }
        }
    }
}

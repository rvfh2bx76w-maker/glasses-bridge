import SwiftUI
import MWDATCore

@main
struct GlassesBridgeApp: App {
    @StateObject private var glasses = GlassesModel()
    @StateObject private var voice = VoiceController()
    @Environment(\.scenePhase) private var scenePhase

    init() {
        // Configure the Meta toolkit once, before anything else touches it.
        // A failure here means the MWDAT block in Info.plist is wrong.
        do { try Wearables.configure() } catch { NSLog("[bridge] DAT configure failed: \(error)") }
    }

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(glasses)
                .environmentObject(voice)
                .onAppear {
                    glasses.start()
                    voice.attach(glasses)
                }
                .onChange(of: scenePhase) { _, phase in
                    if phase == .active {
                        glasses.appBecameActive()
                        voice.appBecameActive()
                    }
                }
                .onOpenURL { url in
                    // glassesbridge://wake and friends come from Shortcuts; anything
                    // else is Meta AI sending you back after you approve the app.
                    if voice.handle(url: url) { return }
                    Task { _ = try? await Wearables.shared.handleUrl(url) }
                }
        }
    }
}

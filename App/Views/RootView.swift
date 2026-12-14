import SwiftUI
import BridgeCore

/// Four tabs: Now (the live job), Jobs (history), Setup (the checklist), Settings.
struct RootView: View {
    @EnvironmentObject private var app: AppModel
    @EnvironmentObject private var setup: SetupModel
    @AppStorage("selectedTab") private var tab = "now"
    @AppStorage("setupSeen") private var setupSeen = false

    var body: some View {
        TabView(selection: $tab) {
            NowView()
                .tabItem { Label("Now", systemImage: "eyeglasses") }
                .tag("now")
            JobsListView()
                .tabItem { Label("Jobs", systemImage: "clock.arrow.circlepath") }
                .tag("jobs")
            SetupView()
                .tabItem { Label("Setup", systemImage: "checklist") }
                .tag("setup")
                .badge(setup.ready ? 0 : Checklist.attention(setup.rows).filter { $0.status == .problem }.count)
            SettingsView()
                .tabItem { Label("Settings", systemImage: "gearshape") }
                .tag("settings")
        }
        .task {
            // First run: show the checklist once, after the first checks have had a moment.
            guard !setupSeen else { return }
            try? await Task.sleep(nanoseconds: 1_500_000_000)
            if !setup.ready { tab = "setup" }
            setupSeen = true
        }
    }
}

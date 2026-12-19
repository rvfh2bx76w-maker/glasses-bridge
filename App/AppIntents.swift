import AppIntents
import BridgeCore

/// Siri, Shortcuts and the iPhone Action button. Each intent runs inside the
/// app (no extension, so a free Apple ID can sign it) without bringing it to
/// the front, and reuses the same commands as the buttons and glassesbridge:// links.
struct IntentFailure: Error, CustomLocalizedStringResourceConvertible {
    let message: String
    var localizedStringResource: LocalizedStringResource { LocalizedStringResource(stringLiteral: message) }
}

@MainActor
private func runCommand(_ command: AppCommand) async throws {
    let app = AppModel.shared
    app.start()
    if let failure = await app.perform(command, from: "Shortcut") {
        throw IntentFailure(message: failure)
    }
}

struct WakeGlassesIntent: AppIntent {
    static var title: LocalizedStringResource = "Wake glasses"
    static var description = IntentDescription("Wakes the glasses conductor on EVO-X1, like a double tap on the glasses.")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult {
        try await runCommand(.wake)
        return .result()
    }
}

struct ReadScreenIntent: AppIntent {
    static var title: LocalizedStringResource = "Read screen"
    static var description = IntentDescription("Reads the screen the glasses are looking at. Hold still for 2 seconds.")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult {
        try await runCommand(.readScreen)
        return .result()
    }
}

struct ListItIntent: AppIntent {
    static var title: LocalizedStringResource = "List it"
    static var description = IntentDescription("Starts List it on the glasses: take photos, describe the item, hear the draft listing.")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult {
        try await runCommand(.module("list-it"))
        return .result()
    }
}

struct MakeAPartIntent: AppIntent {
    static var title: LocalizedStringResource = "Make a part"
    static var description = IntentDescription("Starts Make a part on the glasses: take photos, describe the part, hear the plan.")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult {
        try await runCommand(.module("make-a-part"))
        return .result()
    }
}

struct StopGlassesIntent: AppIntent {
    static var title: LocalizedStringResource = "Stop glasses job"
    static var description = IntentDescription("Stops what the glasses are doing. A finished draft is kept, never posted.")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult {
        try await runCommand(.stop)
        return .result()
    }
}

struct TalkToAGYIntent: AppIntent {
    static var title: LocalizedStringResource = "Talk to Antigravity"
    static var description = IntentDescription("Starts a live 2-way voice conversation with the open Antigravity thread on Helios.")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult {
        try await runCommand(.module("voice-agy"))
        return .result()
    }
}

struct TalkToHermesIntent: AppIntent {
    static var title: LocalizedStringResource = "Talk to Hermes"
    static var description = IntentDescription("Starts a live 2-way voice conversation with the open Hermes thread on Helios.")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult {
        try await runCommand(.module("voice-hermes"))
        return .result()
    }
}

struct GlassesShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: WakeGlassesIntent(),
                    phrases: ["Wake glasses with \(.applicationName)", "Wake \(.applicationName)"],
                    shortTitle: "Wake glasses", systemImageName: "eyeglasses")
        AppShortcut(intent: ReadScreenIntent(),
                    phrases: ["Read the screen with \(.applicationName)", "\(.applicationName) read screen"],
                    shortTitle: "Read screen", systemImageName: "text.viewfinder")
        AppShortcut(intent: TalkToAGYIntent(),
                    phrases: ["Talk to Antigravity with \(.applicationName)", "\(.applicationName) Antigravity"],
                    shortTitle: "Talk to AGY", systemImageName: "waveform.circle")
        AppShortcut(intent: TalkToHermesIntent(),
                    phrases: ["Talk to Hermes with \(.applicationName)", "\(.applicationName) Hermes"],
                    shortTitle: "Talk to Hermes", systemImageName: "bubble.left.and.text.bubble.right")
        AppShortcut(intent: ListItIntent(),
                    phrases: ["List it with \(.applicationName)", "\(.applicationName) list it"],
                    shortTitle: "List it", systemImageName: "tag")
        AppShortcut(intent: MakeAPartIntent(),
                    phrases: ["Make a part with \(.applicationName)", "\(.applicationName) make a part"],
                    shortTitle: "Make a part", systemImageName: "cube")
        AppShortcut(intent: StopGlassesIntent(),
                    phrases: ["Stop \(.applicationName)"],
                    shortTitle: "Stop", systemImageName: "stop.circle")
    }
}

import SwiftUI
import AVFoundation
import AppIntents
import BridgeCore

struct SettingsView: View {
    @EnvironmentObject private var app: AppModel
    @EnvironmentObject private var connection: ConnectionManager
    @EnvironmentObject private var voice: VoiceController
    @EnvironmentObject private var jobs: JobsModel

    @State private var hostText = ""
    @State private var hostError: String?
    @State private var token = ""
    @AppStorage("handsFree") private var handsFree = true
    @AppStorage(VoiceSettings.voiceKey) private var voiceID = ""
    @AppStorage(VoiceSettings.rateKey) private var rate = 0.52
    @AppStorage(GeminiLiveController.voiceKey) private var geminiLiveVoice = GeminiLiveController.defaultVoice
    @State private var confirmClear = false
    @FocusState private var hostFocused: Bool

    var body: some View {
        NavigationStack {
            Form {
                serverSection
                handsFreeSection
                voiceSection
                shortcutsSection
                Section("Diagnostics") {
                    NavigationLink { VideoTestView() } label: { Label("Video test", systemImage: "video") }
                    NavigationLink { DebugLogView() } label: { Label("Debug log", systemImage: "doc.text.magnifyingglass") }
                }
                Section {
                    Button("Clear job history", role: .destructive) { confirmClear = true }
                } footer: {
                    Text("Removes the jobs kept on this iPhone. Jobs on EVO-X1 come back on the next refresh.")
                }
                Section("About") {
                    LabeledContent("App", value: "\(AppModel.appVersion) (\(AppModel.buildNumber))")
                    LabeledContent("Server", value: connection.welcome?.serverVersion ?? connection.reach.report?.version ?? "Unknown")
                    if let up = connection.reach.report?.uptimeSeconds {
                        LabeledContent("Server up for", value: Duration.seconds(up).formatted(.units(allowed: [.days, .hours, .minutes], width: .abbreviated)))
                    }
                }
            }
            .navigationTitle("Settings")
            .onAppear {
                hostText = connection.endpoints.host
                token = Keychain.read("deviceToken") ?? ""
            }
            .confirmationDialog("Clear job history on this iPhone?", isPresented: $confirmClear, titleVisibility: .visible) {
                Button("Clear history", role: .destructive) { jobs.clearHistory() }
            }
        }
    }

    // MARK: Server

    private var serverSection: some View {
        Section {
            TextField("Host and port", text: $hostText)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .keyboardType(.URL)
                .focused($hostFocused)
                .submitLabel(.done)
                .onSubmit(saveHost)
            if let hostError {
                Text(hostError).font(.footnote).foregroundStyle(.red)
            }
            if hostText != connection.endpoints.host {
                Button("Save address", action: saveHost)
            }
            if connection.endpoints.host != ServerEndpoints.defaultHost {
                Button("Use default (\(ServerEndpoints.defaultHost))") {
                    hostText = ServerEndpoints.defaultHost
                    saveHost()
                }
            }
            SecureField("Device token (optional)", text: $token)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .onSubmit(saveToken)
                .onChange(of: token) { _, _ in saveTokenSoon() }
            LabeledContent("Controls", value: connection.control.words)
            LabeledContent("Video", value: connection.media.words)
            DisclosureGroup("Addresses in use") {
                VStack(alignment: .leading, spacing: 4) {
                    Text(connection.endpoints.control.absoluteString)
                    Text(connection.endpoints.media.absoluteString)
                    Text(connection.endpoints.live.absoluteString)
                    Text(connection.endpoints.health.absoluteString)
                    Text(connection.endpoints.jobs().absoluteString)
                }
                .font(.footnote.monospaced())
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
            }
        } header: {
            Text("EVO-X1")
        } footer: {
            Text("Everything uses one address: name and port. The app connects and reconnects by itself.")
        }
    }

    private func saveHost() {
        hostFocused = false
        if connection.setHost(hostText) {
            hostError = nil
            hostText = connection.endpoints.host
        } else {
            hostError = "That isn't a valid address. Use a name and port, like \(ServerEndpoints.defaultHost)."
        }
    }

    @State private var tokenTask: Task<Void, Never>?

    private func saveTokenSoon() {
        tokenTask?.cancel()
        tokenTask = Task {
            try? await Task.sleep(nanoseconds: 800_000_000)
            guard !Task.isCancelled else { return }
            saveToken()
        }
    }

    private func saveToken() {
        let t = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard t != (Keychain.read("deviceToken") ?? "") else { return }
        Keychain.write("deviceToken", t)
        connection.credentialsChanged()
    }

    // MARK: Hands-free

    private var handsFreeSection: some View {
        Section {
            Toggle("Hands-free standby", isOn: $handsFree)
                .onChange(of: handsFree) { _, on in
                    Task {
                        if on { await voice.arm("setting on") } else { voice.stopStandby() }
                    }
                }
            LabeledContent("Glasses buttons", value: voice.buttons.capitalized)
            LabeledContent("Listening with", value: earsWords)
            LabeledContent("“Hey Meta, start”", value: voice.heyMeta == "on" ? "Ready" : "Needs a release build")
            if let p = voice.problem {
                Text(p).font(.footnote).foregroundStyle(.orange)
            }
        } header: {
            Text("Hands-free")
        } footer: {
            Text("Keeps the glasses' touchpad and speech ready in the background, so a double tap wakes the bridge without opening the app.")
        }
    }

    private var earsWords: String {
        switch voice.ears {
        case .glasses: return "Glasses"
        case .phone: return "iPhone"
        case .none: return "Nothing"
        }
    }

    // MARK: Voice

    private var voiceSection: some View {
        Section("Voice") {
            Picker("Voice", selection: $voiceID) {
                Text("Default").tag("")
                ForEach(VoiceSettings.choices, id: \.identifier) { v in
                    Text("\(v.name) (\(v.language))").tag(v.identifier)
                }
            }
            VStack(alignment: .leading) {
                Text("Speed")
                Slider(value: $rate, in: 0.3...0.65) {
                    Text("Speed")
                } minimumValueLabel: {
                    Image(systemName: "tortoise")
                } maximumValueLabel: {
                    Image(systemName: "hare")
                }
            }
            Button {
                voice.say("This is how Glasses Bridge sounds.", interrupt: true)
            } label: {
                Label("Test voice", systemImage: "speaker.wave.2")
            }
            Picker("Gemini Live voice", selection: $geminiLiveVoice) {
                ForEach(GeminiLiveController.voices, id: \.self) { name in
                    Text(name).tag(name)
                }
            }
        }
    }

    // MARK: Shortcuts

    private var shortcutsSection: some View {
        Section {
            ShortcutsLink()
                .shortcutsLinkStyle(.automaticOutline)
                .frame(maxWidth: .infinity)
        } header: {
            Text("Siri and Shortcuts")
        } footer: {
            Text("Say “Wake glasses with Glasses Bridge”, “Read the screen with Glasses Bridge”, “List it with Glasses Bridge”, “Make a part with Glasses Bridge” or “Stop Glasses Bridge”. To use the Action button: Settings › Action Button › Shortcut › Glasses Bridge, then pick one.")
        }
    }
}

// MARK: Diagnostics

struct VideoTestView: View {
    @EnvironmentObject private var glasses: GlassesModel
    @State private var starting = false
    @State private var result: String?

    var body: some View {
        Form {
            Section("Glasses") {
                LabeledContent("Name", value: glasses.glassesName ?? "None")
                LabeledContent("Session", value: glasses.sessionState)
                LabeledContent("Stream", value: glasses.streamState)
                if let b = glasses.battery { LabeledContent("Battery", value: "\(b)%") }
            }
            Section("Stream") {
                LabeledContent("Frames", value: "\(glasses.frames)")
                LabeledContent("Frames per second", value: String(format: "%.1f", glasses.fps))
                LabeledContent("Data rate", value: "\(glasses.bytesPerSecond / 1024) KB/s")
                if glasses.streamRunning {
                    Button("Take photo") { _ = glasses.takePhoto() }
                    Button("Stop video", role: .destructive) { glasses.stopStream() }
                } else {
                    Button {
                        starting = true
                        Task {
                            let r = await glasses.startStream()
                            starting = false
                            switch r {
                            case .running: result = nil
                            case .noGlasses: result = "No glasses connected."
                            case .notAllowed: result = "Camera access isn't allowed in Meta AI."
                            case .failed(let why): result = why
                            }
                        }
                    } label: {
                        HStack {
                            Text("Start video (15 fps)")
                            if starting { Spacer(); ProgressView() }
                        }
                    }
                    .disabled(starting)
                }
                if let result { Text(result).foregroundStyle(.red) }
            }
            if let photo = glasses.lastPhoto {
                Section("Last photo") {
                    Image(uiImage: photo).resizable().scaledToFit().frame(maxHeight: 260)
                }
            }
            if let e = glasses.lastError {
                Section("Last problem") { Text(e).foregroundStyle(.red) }
            }
        }
        .navigationTitle("Video test")
    }
}

struct DebugLogView: View {
    @EnvironmentObject private var log: DebugLog

    var body: some View {
        ScrollViewReader { proxy in
            List(log.lines) { line in
                VStack(alignment: .leading, spacing: 2) {
                    HStack {
                        Text(line.area).font(.caption2.weight(.semibold)).foregroundStyle(.tint)
                        Spacer()
                        Text(line.at, format: .dateTime.hour().minute().second())
                            .font(.caption2).foregroundStyle(.tertiary).monospacedDigit()
                    }
                    Text(line.text).font(.caption.monospaced()).textSelection(.enabled)
                }
                .id(line.id)
            }
            .listStyle(.plain)
            .overlay {
                if log.lines.isEmpty {
                    ContentUnavailableView("Log is empty", systemImage: "doc.text")
                }
            }
            .onAppear { if let last = log.lines.last { proxy.scrollTo(last.id, anchor: .bottom) } }
        }
        .navigationTitle("Debug log")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .primaryAction) {
                ShareLink(item: log.asText) { Image(systemName: "square.and.arrow.up") }
                Button("Clear", role: .destructive) { log.clear() }
            }
        }
    }
}

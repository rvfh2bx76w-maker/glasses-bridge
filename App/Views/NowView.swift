import SwiftUI
import BridgeCore

/// The dashboard: is everything up, what is happening right now, and the
/// big buttons. The glasses drive the work; this screen shows it.
struct NowView: View {
    @EnvironmentObject private var app: AppModel
    @EnvironmentObject private var glasses: GlassesModel
    @EnvironmentObject private var voice: VoiceController
    @EnvironmentObject private var live: GeminiLiveController
    @EnvironmentObject private var connection: ConnectionManager
    @EnvironmentObject private var jobs: JobsModel
    @EnvironmentObject private var setup: SetupModel
    @AppStorage("selectedTab") private var tab = "now"
    @State private var lastFailure: String?
    @State private var showListIt = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 16) {
                    statusRow
                    if !setup.ready {
                        setupBanner.transition(.move(edge: .top).combined(with: .opacity))
                    }
                    if let failure = lastFailure {
                        failureBanner(failure).transition(.opacity)
                    }
                    if let job = jobs.current {
                        NavigationLink(value: job.id) {
                            JobCard(job: job, conductor: jobs.conductor)
                        }
                        .buttonStyle(.plain)
                        .transition(.asymmetric(insertion: .scale(scale: 0.96).combined(with: .opacity),
                                                removal: .opacity))
                        .id(job.id)
                    } else {
                        IdleCard().transition(.opacity)
                    }
                    if needsAnswer {
                        AnswerCard(conductor: jobs.conductor)
                            .transition(.move(edge: .bottom).combined(with: .opacity))
                    }
                    GeminiLiveCard()
                    controls
                    ActivityList(items: jobs.activity.recent(12).reversed())
                }
                .padding()
                .animation(Look.spring, value: jobs.current?.id)
                .animation(Look.spring, value: jobs.current?.status)
                .animation(Look.spring, value: setup.ready)
                .animation(Look.spring, value: needsAnswer)
                .animation(Look.spring, value: lastFailure)
                .animation(Look.spring, value: live.state)
            }
            .navigationTitle("Glasses Bridge")
            .navigationDestination(for: String.self) { JobDetailView(jobID: $0) }
            .sheet(isPresented: $showListIt) {
                SafariView(url: connection.endpoints.listIt).ignoresSafeArea()
            }
            .refreshable {
                connection.reconnectNow()
                await app.refreshJobs()
            }
            .sensoryFeedback(.impact(weight: .medium), trigger: app.commandCount)
            .sensoryFeedback(trigger: jobs.current?.status) { _, new in
                switch new {
                case .done?: return .success
                case .failed?: return .error
                case .waiting?: return .warning
                default: return nil
                }
            }
        }
    }

    private var needsAnswer: Bool {
        let c = jobs.conductor
        return (c.phase == "readback" || c.phase == "confirm_go") && (c.question != nil || !c.options.isEmpty)
    }

    // MARK: Status

    private var statusRow: some View {
        HStack(spacing: 10) {
            StatusPill(title: "Glasses", value: glassesWords, symbol: "eyeglasses",
                       tone: glasses.glassesReady ? .green : (glasses.deviceCount > 0 ? .orange : .red))
            StatusPill(title: "EVO-X1", value: serverWords, symbol: "server.rack",
                       tone: connection.control.isConnected ? .green : (connection.control == .connecting ? .orange : .red),
                       pulsing: connection.control == .connecting)
            StatusPill(title: "Hands-free", value: handsFreeWords, symbol: voice.ears == .none ? "ear.trianglebadge.exclamationmark" : "ear",
                       tone: voice.buttonsActive ? .green : (voice.handsFreeEnabled ? .orange : .gray),
                       pulsing: voice.listenMode != "off")
        }
        .onTapGesture { withAnimation { tab = "setup" } }
        .accessibilityHint("Opens Setup")
    }

    private var glassesWords: String {
        guard glasses.glassesReady else { return glasses.deviceCount > 0 ? "Not connected" : "Not found" }
        var s = "Connected"
        if let b = glasses.battery { s += " · \(b)%" }
        if glasses.worn == false { s += " · off face" }
        return s
    }

    private var serverWords: String {
        if !connection.networkUp { return "No network" }
        return connection.control.words
    }

    private var handsFreeWords: String {
        if !voice.handsFreeEnabled { return "Off" }
        if voice.listenMode != "off" { return "Listening" }
        return voice.buttonsActive ? "Double tap ready" : voice.buttons.capitalized
    }

    private var setupBanner: some View {
        Button { withAnimation { tab = "setup" } } label: {
            HStack(spacing: 12) {
                Image(systemName: "exclamationmark.circle.fill").font(.title2).foregroundStyle(.orange)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Setup needs you").font(.headline)
                    Text(setup.summary).font(.subheadline).foregroundStyle(.secondary).multilineTextAlignment(.leading)
                }
                Spacer()
                Image(systemName: "chevron.right").foregroundStyle(.tertiary)
            }
            .padding(14)
            .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: Look.corner, style: .continuous))
        }
        .buttonStyle(PressableStyle())
    }

    private func failureBanner(_ text: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.red)
            Text(text).font(.subheadline)
            Spacer()
            Button { withAnimation { lastFailure = nil } } label: {
                Image(systemName: "xmark").font(.caption.weight(.bold))
            }
            .accessibilityLabel("Dismiss")
        }
        .padding(12)
        .background(Color.red.opacity(0.1), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    // MARK: Buttons

    private var controls: some View {
        VStack(spacing: 12) {
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)], spacing: 12) {
                BigButton(title: "Wake", symbol: "waveform", tint: .blue) { run(.wake) }
                BigButton(title: "Read screen", symbol: "text.viewfinder", tint: .indigo, busy: app.readScreenBusy) { run(.readScreen) }
                BigButton(title: "List it", symbol: "tag.fill", tint: .teal) { run(.module("list-it")) }
                BigButton(title: "Stop", symbol: "stop.fill", tint: .red) { run(.stop) }
            }
            Button { showListIt = true } label: {
                Label("List with phone", systemImage: "camera.fill")
                    .font(.headline)
                    .frame(maxWidth: .infinity, minHeight: 50)
            }
            .buttonStyle(.borderedProminent)
            .tint(.teal)
            .buttonBorderShape(.roundedRectangle(radius: 14))
            .accessibilityHint("Opens list-it to take photos with this phone, talk with the keyboard's microphone, or list a pile of items")
            let extra = extraModules
            if !extra.isEmpty {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 12)], spacing: 12) {
                    ForEach(extra, id: \.id) { m in
                        Button { run(.module(m.id)) } label: {
                            Label(m.title, systemImage: moduleSymbol(m.id))
                                .font(.headline)
                                .frame(maxWidth: .infinity, minHeight: 50)
                        }
                        .buttonStyle(.bordered)
                        .buttonBorderShape(.roundedRectangle(radius: 14))
                    }
                }
            }
        }
    }

    /// Modules the server offers beyond List it (Make a part, and anything new).
    private var extraModules: [ServerWelcome.Module] {
        let offered = connection.welcome?.modules ?? [ServerWelcome.Module(id: "make-a-part", title: "Make a part")]
        return offered.filter { $0.id != "list-it" && $0.id != "read-screen" }
    }

    private func run(_ c: AppCommand) {
        withAnimation { lastFailure = nil }
        Task {
            if let failure = await app.perform(c, from: "button") {
                withAnimation { lastFailure = failure }
            }
        }
    }
}

// MARK: Gemini Live card

struct GeminiLiveCard: View {
    @EnvironmentObject private var app: AppModel
    @EnvironmentObject private var live: GeminiLiveController
    @AppStorage(GeminiLiveController.voiceKey) private var selectedVoice = GeminiLiveController.defaultVoice

    var body: some View {
        Card {
            HStack(spacing: 12) {
                Image(systemName: symbolName)
                    .font(.title3.weight(.semibold))
                    .foregroundStyle(accentColor)
                    .frame(width: 36, height: 36)
                    .background(accentColor.opacity(0.14), in: Circle())
                    .symbolEffect(.pulse, options: .repeating, isActive: live.state == .live)

                VStack(alignment: .leading, spacing: 2) {
                    Text("Gemini Live").font(.headline)
                    Text(subtitle)
                        .font(.subheadline)
                        .foregroundStyle(subtitleColor)
                }

                Spacer()

                Button {
                    app.toggleGeminiLive()
                } label: {
                    Label(live.state.isActive ? "Stop" : "Start",
                          systemImage: live.state.isActive ? "stop.fill" : "mic.fill")
                        .font(.subheadline.weight(.semibold))
                }
                .buttonStyle(.borderedProminent)
                .tint(live.state.isActive ? .red : .purple)
                .buttonBorderShape(.capsule)
            }

            if case .error(let message) = live.state {
                HStack(alignment: .top, spacing: 8) {
                    Text(message)
                        .font(.footnote)
                        .foregroundStyle(.red)
                    Spacer()
                    Button("Dismiss") { live.dismissError() }
                        .font(.footnote.weight(.semibold))
                }
            }

            if live.state.isActive || !live.userTranscript.isEmpty || !live.modelTranscript.isEmpty {
                Divider()
                if !live.userTranscript.isEmpty {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("You").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                        Text(live.userTranscript).font(.subheadline).textSelection(.enabled)
                    }
                }
                if !live.modelTranscript.isEmpty {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Gemini (\(live.activeVoice))").font(.caption.weight(.semibold)).foregroundStyle(.purple)
                        Text(live.modelTranscript).font(.subheadline).textSelection(.enabled)
                    }
                }
                if live.state == .live && live.userTranscript.isEmpty && live.modelTranscript.isEmpty {
                    Text("Listening… speak naturally through your glasses or iPhone.")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }
                if let tool = live.lastToolStatus, !tool.isEmpty {
                    Label(tool, systemImage: "wrench.and.screwdriver")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    private var symbolName: String {
        switch live.state {
        case .live: return "waveform.circle.fill"
        case .connecting: return "antenna.radiowaves.left.and.right"
        case .error: return "exclamationmark.triangle.fill"
        case .off: return "sparkles"
        }
    }

    private var accentColor: Color {
        switch live.state {
        case .live: return .purple
        case .connecting: return .orange
        case .error: return .red
        case .off: return .secondary
        }
    }

    private var subtitle: String {
        switch live.state {
        case .off: return "Full-duplex voice · \(selectedVoice)"
        case .connecting: return "Connecting to EVO-X1…"
        case .live: return live.isSpeaking ? "Speaking · \(live.activeVoice)" : "Listening · \(live.activeVoice)"
        case .error: return "Unable to connect"
        }
    }

    private var subtitleColor: Color {
        if case .error = live.state { return .red }
        if live.state == .live { return .purple }
        return .secondary
    }
}

// MARK: Job card

struct JobCard: View {
    let job: Job
    let conductor: ConductorState

    var body: some View {
        Card {
            HStack(spacing: 10) {
                Image(systemName: moduleSymbol(job.module))
                    .font(.title3)
                    .foregroundStyle(job.status.color)
                    .frame(width: 36, height: 36)
                    .background(job.status.color.opacity(0.14), in: Circle())
                VStack(alignment: .leading, spacing: 2) {
                    Text(job.title).font(.headline)
                    Text(job.started, format: .dateTime.hour().minute())
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                StatusBadge(status: job.status)
            }
            ProgressTrack(status: job.status)

            if let heard = heardText {
                Label {
                    Text("“\(heard)”").font(.body).italic()
                } icon: {
                    Image(systemName: "quote.bubble").foregroundStyle(.blue)
                }
                .transition(.opacity)
            }

            if !job.images.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(job.images, id: \.self) { Thumbnail(path: $0) }
                    }
                }
            }
            if job.status == .capturing, conductor.jobID == job.id || conductor.phase == "capture" {
                Text(photoCountWords).font(.subheadline).foregroundStyle(.secondary)
            }

            if let latest = job.latest([.working, .info, .readback, .asked, .error]), !job.status.isFinished || latest.kind == .error {
                Label(latest.text, systemImage: latest.kind.symbol)
                    .font(.subheadline)
                    .foregroundStyle(latest.kind == .error ? .red : .secondary)
                    .contentTransition(.opacity)
            }

            if let result = job.result, !result.isEmpty {
                Divider()
                Text(result)
                    .font(.body)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(12)
                    .background(Color.green.opacity(0.08), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
            HStack {
                Spacer()
                Text("Details").font(.footnote.weight(.semibold))
                Image(systemName: "chevron.right").font(.footnote)
            }
            .foregroundStyle(.secondary)
        }
        .accessibilityElement(children: .contain)
    }

    private var heardText: String? {
        if let h = job.latest([.heard, .answer])?.text, !h.isEmpty { return h }
        if conductor.jobID == job.id, !conductor.transcript.isEmpty { return conductor.transcript }
        return nil
    }

    private var photoCountWords: String {
        let n = conductor.photos
        if conductor.maxPhotos > 0 { return "\(n) of up to \(conductor.maxPhotos) photos" }
        return n == 1 ? "1 photo" : "\(n) photos"
    }
}

struct IdleCard: View {
    @EnvironmentObject private var voice: VoiceController

    var body: some View {
        Card {
            HStack(spacing: 14) {
                Image(systemName: "eyeglasses")
                    .font(.largeTitle)
                    .foregroundStyle(.tint)
                    .symbolEffect(.pulse, options: .repeating, isActive: voice.listenMode != "off")
                VStack(alignment: .leading, spacing: 4) {
                    Text("Nothing running").font(.headline)
                    Text(hint).font(.subheadline).foregroundStyle(.secondary)
                }
            }
        }
    }

    private var hint: String {
        if voice.buttonsActive { return "Double tap the glasses, or tap Wake below." }
        return "Tap Wake below, or use Siri: “Wake glasses with Glasses Bridge.”"
    }
}

/// The conductor's open question, with tappable options.
struct AnswerCard: View {
    @EnvironmentObject private var app: AppModel
    let conductor: ConductorState

    var body: some View {
        Card {
            Label("Your turn", systemImage: "hand.raised.fill")
                .font(.headline).foregroundStyle(.purple)
            if let q = conductor.question, !q.isEmpty {
                Text(q).font(.body)
            }
            if !conductor.options.isEmpty {
                VStack(spacing: 8) {
                    ForEach(Array(conductor.options.enumerated()), id: \.offset) { _, option in
                        Button { app.answer(option) } label: {
                            Text(option)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(.vertical, 6)
                        }
                        .buttonStyle(.bordered)
                    }
                }
            }
            HStack(spacing: 10) {
                Button { Task { await app.perform(.verb("go"), from: "button") } } label: {
                    Label("Go", systemImage: "checkmark").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent).tint(.green)
                Button { Task { await app.perform(.verb("repeat"), from: "button") } } label: {
                    Label("Repeat", systemImage: "arrow.counterclockwise").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            .controlSize(.large)
            if !conductor.hint.isEmpty {
                Text(conductor.hint).font(.footnote).foregroundStyle(.secondary)
            }
        }
    }
}

// MARK: Activity

struct ActivityList: View {
    let items: [ActivityItem]

    var body: some View {
        if !items.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                Text("Recent").font(.headline)
                ForEach(items) { item in
                    HStack(alignment: .firstTextBaseline, spacing: 10) {
                        Image(systemName: item.kind.symbol)
                            .foregroundStyle(item.kind.color)
                            .frame(width: 20)
                        Text(item.text)
                            .font(.subheadline)
                            .foregroundStyle(item.kind == .error ? .red : .primary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        Text(item.at, style: .relative)
                            .font(.caption2)
                            .foregroundStyle(.tertiary)
                            .monospacedDigit()
                    }
                    .transition(.move(edge: .top).combined(with: .opacity))
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .animation(Look.spring, value: items.map(\.id))
        }
    }
}

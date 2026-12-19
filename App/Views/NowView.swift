import SwiftUI
import BridgeCore

/// Clean, dark, voice-first Gemini Live screen for Meta glasses.
/// One glowing orb to talk naturally with native Gemini Live (`Aoede`),
/// a live glasses camera Vision toggle, compact transcript/tool pill,
/// and a collapsible Quick actions drawer for secondary tools.
struct NowView: View {
    @EnvironmentObject private var app: AppModel
    @EnvironmentObject private var glasses: GlassesModel
    @EnvironmentObject private var voice: VoiceController
    @EnvironmentObject private var live: GeminiLiveController
    @EnvironmentObject private var connection: ConnectionManager
    @EnvironmentObject private var jobs: JobsModel
    @EnvironmentObject private var setup: SetupModel
    @AppStorage("selectedTab") private var tab = "now"
    @AppStorage(GeminiLiveController.voiceKey) private var selectedVoice = GeminiLiveController.defaultVoice
    @State private var lastFailure: String?
    @State private var showListIt = false
    @State private var showQuickActions = false
    @State private var orbPulse = false

    var body: some View {
        NavigationStack {
            ZStack {
                backgroundGradient
                    .ignoresSafeArea()

                ScrollView {
                    VStack(spacing: 24) {
                        topStatusBar

                        if !setup.ready {
                            setupBanner
                        }
                        if let failure = lastFailure {
                            failureBanner(failure)
                        }

                        Spacer(minLength: 18)

                        liveOrbSection

                        transcriptPill

                        if case .error(let message) = live.state {
                            HStack(alignment: .top, spacing: 8) {
                                Image(systemName: "exclamationmark.triangle.fill")
                                    .foregroundStyle(.red)
                                Text(message)
                                    .font(.footnote)
                                    .foregroundStyle(.white.opacity(0.9))
                                Spacer()
                                Button("Dismiss") { live.dismissError() }
                                    .font(.footnote.weight(.semibold))
                                    .foregroundStyle(.white)
                            }
                            .padding(12)
                            .background(Color.red.opacity(0.2), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                        }

                        if needsAnswer {
                            AnswerCard(conductor: jobs.conductor)
                        } else if let job = jobs.current, !job.status.isFinished {
                            NavigationLink(value: job.id) {
                                JobCard(job: job, conductor: jobs.conductor)
                            }
                            .buttonStyle(.plain)
                        }

                        quickActionsDrawer
                    }
                    .padding(.horizontal, 20)
                    .padding(.top, 12)
                    .padding(.bottom, 28)
                    .animation(Look.spring, value: live.state)
                    .animation(Look.spring, value: live.visionEnabled)
                    .animation(Look.spring, value: showQuickActions)
                    .animation(Look.spring, value: needsAnswer)
                }
            }
            .toolbar(.hidden, for: .navigationBar)
            .preferredColorScheme(.dark)
            .navigationDestination(for: String.self) { JobDetailView(jobID: $0) }
            .sheet(isPresented: $showListIt) {
                SafariView(url: connection.endpoints.listIt).ignoresSafeArea()
            }
            .refreshable {
                connection.reconnectNow()
                await app.refreshJobs()
            }
            .sensoryFeedback(.impact(weight: .medium), trigger: app.commandCount)
            .sensoryFeedback(.impact(weight: .light), trigger: live.state)
            .onAppear { orbPulse = true }
        }
    }

    // MARK: Background

    private var backgroundGradient: some View {
        ZStack {
            Color(red: 0.04, green: 0.05, blue: 0.09)
            RadialGradient(
                colors: [orbPrimaryColor.opacity(live.state == .live ? 0.30 : 0.14), .clear],
                center: .center,
                startRadius: 20,
                endRadius: 340
            )
            .offset(y: -40)
            .animation(.easeInOut(duration: 0.6), value: live.state)
            .animation(.easeInOut(duration: 0.35), value: live.isSpeaking)
        }
    }

    private var orbPrimaryColor: Color {
        switch live.state {
        case .live:
            return live.isSpeaking ? Color(red: 0.25, green: 0.80, blue: 0.96) : Color(red: 0.56, green: 0.38, blue: 0.98)
        case .connecting:
            return .orange
        case .error:
            return .red
        case .off:
            return Color(red: 0.38, green: 0.44, blue: 0.88)
        }
    }

    private var orbSecondaryColor: Color {
        switch live.state {
        case .live:
            return live.isSpeaking ? Color(red: 0.38, green: 0.48, blue: 1.0) : Color(red: 0.22, green: 0.68, blue: 0.96)
        case .connecting:
            return .yellow
        case .error:
            return .orange
        case .off:
            return Color(red: 0.22, green: 0.30, blue: 0.62)
        }
    }

    // MARK: Top Status Bar

    private var topStatusBar: some View {
        HStack(spacing: 8) {
            Button { withAnimation { tab = "setup" } } label: {
                HStack(spacing: 6) {
                    Circle()
                        .fill(glasses.glassesReady ? Color.green : (glasses.deviceCount > 0 ? Color.orange : Color.red))
                        .frame(width: 7, height: 7)
                    Image(systemName: "eyeglasses")
                        .font(.caption.weight(.semibold))
                    Text(glassesLabel)
                        .font(.caption.weight(.medium))
                }
                .foregroundStyle(.white.opacity(0.9))
                .padding(.horizontal, 11)
                .padding(.vertical, 7)
                .background(.white.opacity(0.08), in: Capsule())
            }
            .buttonStyle(.plain)

            Button { withAnimation { tab = "setup" } } label: {
                HStack(spacing: 6) {
                    Circle()
                        .fill(connection.control.isConnected ? Color.green : (connection.control == .connecting ? Color.orange : Color.red))
                        .frame(width: 7, height: 7)
                    Text("EVO-X1")
                        .font(.caption.weight(.medium))
                }
                .foregroundStyle(.white.opacity(0.85))
                .padding(.horizontal, 11)
                .padding(.vertical, 7)
                .background(.white.opacity(0.08), in: Capsule())
            }
            .buttonStyle(.plain)

            Spacer()

            visionToggleBadge
        }
    }

    private var visionToggleBadge: some View {
        let active = live.visionEnabled && glasses.streamRunning
        return Button {
            app.toggleLiveVision()
        } label: {
            HStack(spacing: 6) {
                Image(systemName: live.visionEnabled ? "video.fill" : "video.slash.fill")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(active ? .cyan : (live.visionEnabled ? .white : .white.opacity(0.45)))
                Text(live.visionEnabled ? (glasses.streamRunning ? "Vision ON" : "Vision") : "Vision OFF")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(active ? .cyan : (live.visionEnabled ? .white.opacity(0.9) : .white.opacity(0.55)))
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .background(
                active ? Color.cyan.opacity(0.18) : Color.white.opacity(0.08),
                in: Capsule()
            )
            .overlay(
                Capsule()
                    .strokeBorder(active ? Color.cyan.opacity(0.45) : Color.white.opacity(0.12), lineWidth: 1)
            )
        }
        .buttonStyle(.plain)
        .accessibilityLabel(live.visionEnabled ? "Turn live glasses vision off" : "Turn live glasses vision on")
    }

    private var glassesLabel: String {
        guard glasses.glassesReady else { return "No glasses" }
        if let b = glasses.battery { return "\(b)%" }
        return "Ready"
    }

    // MARK: Centered Glowing Live Orb

    private var liveOrbSection: some View {
        VStack(spacing: 22) {
            Button {
                app.toggleGeminiLive()
            } label: {
                ZStack {
                    if live.state == .live {
                        Circle()
                            .stroke(orbPrimaryColor.opacity(0.28), lineWidth: 2)
                            .frame(width: 228, height: 228)
                            .scaleEffect(orbPulse ? (live.isSpeaking ? 1.12 : 1.05) : 0.94)
                            .opacity(orbPulse ? 0.25 : 0.7)
                            .animation(.easeInOut(duration: live.isSpeaking ? 0.9 : 1.8).repeatForever(autoreverses: true),
                                       value: orbPulse)

                        Circle()
                            .stroke(orbSecondaryColor.opacity(0.22), lineWidth: 1.5)
                            .frame(width: 202, height: 202)
                            .scaleEffect(orbPulse ? 1.06 : 0.96)
                            .animation(.easeInOut(duration: 1.4).repeatForever(autoreverses: true),
                                       value: orbPulse)
                    }

                    Circle()
                        .fill(
                            RadialGradient(
                                colors: [orbPrimaryColor.opacity(0.95), orbSecondaryColor.opacity(0.65), Color.black.opacity(0.4)],
                                center: .topLeading,
                                startRadius: 12,
                                endRadius: 150
                            )
                        )
                        .frame(width: 176, height: 176)
                        .shadow(color: orbPrimaryColor.opacity(live.state == .live ? 0.65 : 0.28), radius: live.state == .live ? 36 : 18)
                        .overlay(
                            Circle()
                                .strokeBorder(.white.opacity(0.28), lineWidth: 1)
                        )
                        .scaleEffect(live.state == .live && live.isSpeaking ? 1.04 : 1.0)
                        .animation(.easeInOut(duration: 0.35), value: live.isSpeaking)

                    Image(systemName: orbSymbol)
                        .font(.system(size: 50, weight: .medium))
                        .foregroundStyle(.white)
                        .symbolEffect(.variableColor.iterative, isActive: live.state == .connecting)
                        .symbolEffect(.pulse, options: .repeating, isActive: live.state == .live && live.isSpeaking)
                }
                .frame(width: 244, height: 244)
            }
            .buttonStyle(PressableStyle())
            .accessibilityLabel(live.state.isActive ? "Stop Gemini Live" : "Start Gemini Live")

            VStack(spacing: 6) {
                Text(orbTitle)
                    .font(.title2.weight(.semibold))
                    .foregroundStyle(.white)
                Text(orbSubtitle)
                    .font(.subheadline)
                    .foregroundStyle(.white.opacity(0.65))
            }
        }
    }

    private var orbSymbol: String {
        switch live.state {
        case .off: return "mic.fill"
        case .connecting: return "antenna.radiowaves.left.and.right"
        case .live: return live.isSpeaking ? "waveform" : "mic.fill"
        case .error: return "exclamationmark.triangle.fill"
        }
    }

    private var orbTitle: String {
        switch live.state {
        case .off: return "Tap to talk"
        case .connecting: return "Connecting…"
        case .live: return live.isSpeaking ? "Speaking" : "Listening"
        case .error: return "Connection issue"
        }
    }

    private var orbSubtitle: String {
        switch live.state {
        case .off:
            return "Gemini Live · \(selectedVoice)"
        case .connecting:
            return "Starting native voice over Tailscale…"
        case .live:
            let visionPart = (live.visionEnabled && glasses.streamRunning) ? " · Vision live" : ""
            return "\(live.activeVoice)\(visionPart) · Tap to stop"
        case .error:
            return "Tap orb to retry"
        }
    }

    // MARK: Compact Live Transcript / Status Pill

    private var transcriptPill: some View {
        VStack(alignment: .leading, spacing: 8) {
            if !live.userTranscript.isEmpty {
                Text(live.userTranscript)
                    .font(.subheadline)
                    .foregroundStyle(.white.opacity(0.70))
                    .lineLimit(2)
            }
            if !live.modelTranscript.isEmpty {
                Text(live.modelTranscript)
                    .font(.body)
                    .foregroundStyle(.white.opacity(0.95))
                    .lineLimit(4)
                    .textSelection(.enabled)
            }
            if live.userTranscript.isEmpty && live.modelTranscript.isEmpty {
                Text(live.state == .live
                     ? "Say anything — ask about what you see, Antigravity, or Hermes."
                     : "Native voice + live Meta glasses vision + AGY & Hermes tools.")
                    .font(.subheadline)
                    .foregroundStyle(.white.opacity(0.55))
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: .infinity)
            }
            if let tool = live.lastToolStatus, !tool.isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: "sparkles")
                        .font(.caption2)
                    Text(tool)
                        .font(.caption)
                        .lineLimit(1)
                }
                .foregroundStyle(.cyan.opacity(0.9))
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(Color.cyan.opacity(0.12), in: Capsule())
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(.white.opacity(0.10), lineWidth: 1)
        )
    }

    // MARK: Collapsible Quick Actions

    private var quickActionsDrawer: some View {
        DisclosureGroup(isExpanded: $showQuickActions) {
            VStack(spacing: 10) {
                LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 10) {
                    quickButton("List it", symbol: "tag.fill", tint: .teal) { run(.module("list-it")) }
                    quickButton("Make a part", symbol: "cube.fill", tint: .orange) { run(.module("make-a-part")) }
                    quickButton("List w/ phone", symbol: "camera.fill", tint: .blue) { showListIt = true }
                    quickButton("Read screen", symbol: "text.viewfinder", tint: .indigo) { run(.readScreen) }
                    quickButton("Jobs", symbol: "list.bullet.rectangle", tint: .purple) { withAnimation { tab = "jobs" } }
                    quickButton("Settings", symbol: "gearshape.fill", tint: .gray) { withAnimation { tab = "settings" } }
                }
                if live.state.isActive || jobs.current?.status.isFinished == false {
                    Button { run(.stop) } label: {
                        Label("Stop active session", systemImage: "stop.fill")
                            .font(.subheadline.weight(.semibold))
                            .frame(maxWidth: .infinity, minHeight: 42)
                    }
                    .buttonStyle(.bordered)
                    .tint(.red)
                }
            }
            .padding(.top, 12)
        } label: {
            Text("Quick actions")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.white.opacity(0.78))
        }
        .tint(.white.opacity(0.65))
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .background(.white.opacity(0.05), in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .strokeBorder(.white.opacity(0.09), lineWidth: 1)
        )
    }

    private func quickButton(_ title: String, symbol: String, tint: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: symbol)
                    .foregroundStyle(tint)
                Text(title)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(.white.opacity(0.92))
                Spacer()
            }
            .padding(.horizontal, 12)
            .frame(maxWidth: .infinity, minHeight: 44)
            .background(.white.opacity(0.07), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
        .buttonStyle(PressableStyle())
    }

    // MARK: Banners

    private var needsAnswer: Bool {
        let c = jobs.conductor
        return (c.phase == "readback" || c.phase == "confirm_go") && (c.question != nil || !c.options.isEmpty)
    }

    private var setupBanner: some View {
        Button { withAnimation { tab = "setup" } } label: {
            HStack(spacing: 10) {
                Image(systemName: "exclamationmark.circle.fill").foregroundStyle(.orange)
                Text(setup.summary).font(.footnote).foregroundStyle(.white.opacity(0.88)).lineLimit(2)
                Spacer()
                Image(systemName: "chevron.right").font(.caption).foregroundStyle(.white.opacity(0.5))
            }
            .padding(12)
            .background(Color.orange.opacity(0.16), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        }
        .buttonStyle(PressableStyle())
    }

    private func failureBanner(_ text: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.red)
            Text(text).font(.footnote).foregroundStyle(.white.opacity(0.92))
            Spacer()
            Button { withAnimation { lastFailure = nil } } label: {
                Image(systemName: "xmark").font(.caption.weight(.bold)).foregroundStyle(.white.opacity(0.75))
            }
            .accessibilityLabel("Dismiss")
        }
        .padding(12)
        .background(Color.red.opacity(0.18), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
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

import SwiftUI
import BridgeCore

// MARK: Look

enum Look {
    static let corner: CGFloat = 18
    static let spring = Animation.spring(response: 0.42, dampingFraction: 0.86)
}

extension JobStatus {
    var color: Color {
        switch self {
        case .listening: return .blue
        case .capturing: return .teal
        case .describing: return .indigo
        case .working: return .orange
        case .waiting: return .purple
        case .done: return .green
        case .failed: return .red
        case .stopped: return .gray
        }
    }

    var symbol: String {
        switch self {
        case .listening: return "ear"
        case .capturing: return "camera.fill"
        case .describing: return "text.bubble.fill"
        case .working: return "gearshape.2.fill"
        case .waiting: return "hand.raised.fill"
        case .done: return "checkmark.circle.fill"
        case .failed: return "exclamationmark.triangle.fill"
        case .stopped: return "stop.circle.fill"
        }
    }
}

extension StepKind {
    var symbol: String {
        switch self {
        case .heard: return "quote.bubble"
        case .photo: return "camera"
        case .working: return "gearshape.2"
        case .readback: return "speaker.wave.2"
        case .asked: return "questionmark.bubble"
        case .answer: return "person.wave.2"
        case .result: return "checkmark.seal"
        case .error: return "exclamationmark.triangle"
        case .info: return "info.circle"
        case .said: return "speaker.wave.1"
        }
    }

    var color: Color {
        switch self {
        case .heard, .answer: return .blue
        case .photo: return .teal
        case .working: return .orange
        case .readback, .said: return .purple
        case .asked: return .indigo
        case .result: return .green
        case .error: return .red
        case .info: return .gray
        }
    }

    var label: String {
        switch self {
        case .heard: return "You said"
        case .photo: return "Photo"
        case .working: return "Working"
        case .readback: return "Read back"
        case .asked: return "Asked you"
        case .answer: return "You answered"
        case .result: return "Result"
        case .error: return "Problem"
        case .info: return "Note"
        case .said: return "Said"
        }
    }
}

func moduleSymbol(_ module: String) -> String {
    switch module {
    case "list-it": return "tag.fill"
    case "make-a-part": return "cube.fill"
    case "read-screen": return "text.viewfinder"
    case "voice-agy": return "waveform.circle.fill"
    case "voice-hermes": return "bubble.left.and.text.bubble.right.fill"
    default: return "sparkles"
    }
}

extension ActivityItem.Kind {
    var symbol: String {
        switch self {
        case .heard: return "quote.bubble.fill"
        case .said: return "speaker.wave.2.fill"
        case .error: return "exclamationmark.triangle.fill"
        case .info: return "info.circle.fill"
        case .button: return "hand.tap.fill"
        case .sent: return "paperplane.fill"
        }
    }

    var color: Color {
        switch self {
        case .heard: return .blue
        case .said: return .purple
        case .error: return .red
        case .info: return .gray
        case .button: return .teal
        case .sent: return .indigo
        }
    }
}

// MARK: Pieces

struct StatusBadge: View {
    let status: JobStatus

    var body: some View {
        Label(status.label, systemImage: status.symbol)
            .font(.caption.weight(.semibold))
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background(status.color.opacity(0.16), in: Capsule())
            .foregroundStyle(status.color)
            .contentTransition(.opacity)
            .accessibilityLabel("Status: \(status.label)")
    }
}

/// Five steps from "listening" to "your turn", filled as the job moves.
struct ProgressTrack: View {
    let status: JobStatus
    private let names = ["Listen", "Photos", "Describe", "Work", "You"]

    var body: some View {
        HStack(spacing: 4) {
            ForEach(0..<names.count, id: \.self) { i in
                VStack(spacing: 4) {
                    Capsule()
                        .fill(fill(i))
                        .frame(height: 6)
                    Text(names[i])
                        .font(.caption2)
                        .foregroundStyle(i <= status.stage ? .primary : .tertiary)
                        .lineLimit(1)
                        .minimumScaleFactor(0.7)
                }
            }
        }
        .animation(Look.spring, value: status)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Progress: \(status.label)")
    }

    private func fill(_ i: Int) -> Color {
        if status == .failed { return i <= 3 ? Color.red.opacity(0.7) : Color.secondary.opacity(0.2) }
        if status == .stopped { return Color.secondary.opacity(i <= 3 ? 0.5 : 0.2) }
        if status == .done { return .green }
        if i < status.stage { return status.color.opacity(0.55) }
        if i == status.stage { return status.color }
        return Color.secondary.opacity(0.2)
    }
}

/// A small coloured status line for the top of the Now screen.
struct StatusPill: View {
    let title: String
    let value: String
    let symbol: String
    let tone: Color
    var pulsing = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                Image(systemName: symbol)
                    .symbolEffect(.pulse, options: .repeating, isActive: pulsing)
                    .foregroundStyle(tone)
                Text(title)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
            }
            Text(value)
                .font(.subheadline.weight(.semibold))
                .lineLimit(2)
                .minimumScaleFactor(0.8)
                .contentTransition(.opacity)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(.background.secondary, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(alignment: .topTrailing) {
            Circle().fill(tone).frame(width: 8, height: 8).padding(10)
        }
        .accessibilityElement(children: .combine)
    }
}

/// The big round-cornered command buttons.
struct BigButton: View {
    let title: String
    let symbol: String
    var tint: Color = .accentColor
    var busy = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(spacing: 8) {
                ZStack {
                    if busy {
                        ProgressView().tint(.white)
                    } else {
                        Image(systemName: symbol).font(.title2.weight(.semibold))
                    }
                }
                .frame(height: 30)
                Text(title)
                    .font(.headline)
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
            }
            .frame(maxWidth: .infinity, minHeight: 92)
            .foregroundStyle(.white)
            .background(tint.gradient, in: RoundedRectangle(cornerRadius: Look.corner, style: .continuous))
        }
        .buttonStyle(PressableStyle())
        .disabled(busy)
        .accessibilityLabel(title)
    }
}

struct PressableStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed ? 0.96 : 1)
            .opacity(configuration.isPressed ? 0.85 : 1)
            .animation(.spring(response: 0.25, dampingFraction: 0.7), value: configuration.isPressed)
    }
}

struct Card<Content: View>: View {
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 12) { content }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.background.secondary, in: RoundedRectangle(cornerRadius: Look.corner, style: .continuous))
    }
}

// MARK: Pictures

/// A job picture from the server (or one the phone kept), cached on disk.
struct RemoteImage: View {
    let path: String
    var contentMode: ContentMode = .fill
    @EnvironmentObject private var connection: ConnectionManager
    @State private var image: UIImage?
    @State private var failed = false

    var body: some View {
        ZStack {
            Color.secondary.opacity(0.12)
            if let image {
                Image(uiImage: image)
                    .resizable()
                    .aspectRatio(contentMode: contentMode)
                    .transition(.opacity)
            } else if failed {
                Image(systemName: "photo").foregroundStyle(.secondary)
            } else {
                ProgressView()
            }
        }
        .task(id: path) { await load() }
        .animation(.easeOut(duration: 0.2), value: image != nil)
    }

    private func load() async {
        if path.hasPrefix("phone:") {
            image = await ImageStore.shared.local(path: path)
        } else if let url = connection.endpoints.resource(path) {
            image = await ImageStore.shared.image(url, token: connection.token)
        }
        failed = image == nil
    }
}

struct Thumbnail: View {
    let path: String
    var size: CGFloat = 72
    @State private var showing = false

    var body: some View {
        Button { showing = true } label: {
            RemoteImage(path: path)
                .frame(width: size, height: size)
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Photo. Double-tap to view.")
        .fullScreenCover(isPresented: $showing) { ImageViewer(path: path) }
    }
}

struct ImageViewer: View {
    let path: String
    @Environment(\.dismiss) private var dismiss
    @State private var scale: CGFloat = 1
    @State private var lastScale: CGFloat = 1

    var body: some View {
        NavigationStack {
            RemoteImage(path: path, contentMode: .fit)
                .scaleEffect(scale)
                .gesture(MagnifyGesture()
                    .onChanged { scale = max(1, min(lastScale * $0.magnification, 5)) }
                    .onEnded { _ in lastScale = scale })
                .onTapGesture(count: 2) {
                    withAnimation(Look.spring) { scale = scale > 1 ? 1 : 2.5; lastScale = scale }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(Color.black)
                .toolbar {
                    ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
                }
                .toolbarBackground(.visible, for: .navigationBar)
        }
    }
}

import Foundation
import os

/// A short in-memory log the Settings screen shows, so a problem can be read
/// on the phone without Xcode. Also goes to the system log.
@MainActor
final class DebugLog: ObservableObject {
    static let shared = DebugLog()

    struct Line: Identifiable, Equatable {
        let id = UUID()
        let at: Date
        let area: String
        let text: String
    }

    @Published private(set) var lines: [Line] = []
    private let limit = 600
    private let os = Logger(subsystem: "io.local.glassesbridge", category: "bridge")

    func add(_ area: String, _ text: String) {
        os.log("[\(area, privacy: .public)] \(text, privacy: .public)")
        lines.append(Line(at: Date(), area: area, text: text))
        if lines.count > limit { lines.removeFirst(lines.count - limit) }
    }

    func clear() { lines.removeAll() }

    var asText: String {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss.SSS"
        return lines.map { "\(f.string(from: $0.at)) [\($0.area)] \($0.text)" }.joined(separator: "\n")
    }
}

/// Log from any thread.
func blog(_ area: String, _ text: String) {
    Task { @MainActor in DebugLog.shared.add(area, text) }
}

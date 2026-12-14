import Foundation

/// Short generated tones, so no sound files ship with the app.
enum Tones {
    /// (frequency Hz, milliseconds) steps; 0 Hz is a gap.
    static let patterns: [String: [(Double, Int)]] = [
        "wake": [(660, 90), (0, 30), (880, 120)],
        "start": [(880, 120)],
        "listen": [(990, 70)],
        "shutter": [(1500, 35), (0, 25), (1100, 35)],
        "done": [(880, 90), (0, 30), (660, 120)],
        "ok": [(740, 70), (0, 50), (740, 70)],
        "attention": [(880, 70), (0, 50), (880, 70), (0, 50), (1175, 140)],
        "error": [(330, 140), (0, 40), (262, 220)],
        "end": [(660, 90), (0, 30), (440, 160)],
        "sleep": [(523, 100), (0, 30), (392, 180)],
    ]

    static func wav(for name: String) -> Data? {
        guard let steps = patterns[name] else { return nil }
        let rate = 22_050
        var samples: [Int16] = []
        for (freq, ms) in steps {
            let n = rate * ms / 1000
            let fade = max(1, min(n / 4, rate / 200))
            for i in 0..<n {
                var v = 0.0
                if freq > 0 {
                    let env = Double(min(i, n - 1 - i, fade)) / Double(fade)
                    v = sin(2 * Double.pi * freq * Double(i) / Double(rate)) * 0.35 * min(env, 1)
                }
                samples.append(Int16(v * Double(Int16.max)))
            }
        }
        var d = Data()
        func put32(_ x: UInt32) { var le = x.littleEndian; d.append(Data(bytes: &le, count: 4)) }
        func put16(_ x: UInt16) { var le = x.littleEndian; d.append(Data(bytes: &le, count: 2)) }
        let bytes = UInt32(samples.count * 2)
        d.append(contentsOf: Array("RIFF".utf8)); put32(36 + bytes)
        d.append(contentsOf: Array("WAVE".utf8))
        d.append(contentsOf: Array("fmt ".utf8)); put32(16); put16(1); put16(1)
        put32(UInt32(rate)); put32(UInt32(rate * 2)); put16(2); put16(16)
        d.append(contentsOf: Array("data".utf8)); put32(bytes)
        samples.withUnsafeBytes { d.append(contentsOf: $0) }
        return d
    }
}

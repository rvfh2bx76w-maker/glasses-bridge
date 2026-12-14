import Foundation
import UIKit
import BridgeCore

/// Plain HTTPS calls to the server: /health, /jobs.json and job pictures.
/// Auth is the Tailscale login (tailscale serve adds it); the optional device
/// token from Settings goes along as a bearer token.
enum ServerAPI {
    private static let session: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 8
        cfg.timeoutIntervalForResource = 20
        cfg.waitsForConnectivity = false
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: cfg)
    }()

    static func request(_ url: URL, token: String) -> URLRequest {
        var r = URLRequest(url: url)
        if !token.isEmpty { r.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        return r
    }

    static func health(_ endpoints: ServerEndpoints, token: String) async -> ServerReach {
        do {
            let (data, response) = try await session.data(for: request(endpoints.health, token: token))
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            if let report = HealthReport.parse(data) { return .reachable(report) }
            return .wrongService(code == 200 ? "It didn't send a health report." : "It said \(code).")
        } catch {
            return .unreachable(plainWords(error))
        }
    }

    static func jobs(_ endpoints: ServerEndpoints, token: String, limit: Int = 50) async throws -> [Job] {
        let (data, response) = try await session.data(for: request(endpoints.jobs(limit: limit), token: token))
        guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
        guard let list = JSONValue.parse(data)?["jobs"]?.arrayValue else { return [] }
        return list.compactMap { Job.decode($0) }
    }

    static func data(_ url: URL, token: String) async throws -> Data {
        let (data, response) = try await session.data(for: request(url, token: token))
        guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
        return data
    }

    /// An error as a person would say it.
    static func plainWords(_ error: Error) -> String {
        let ns = error as NSError
        guard ns.domain == NSURLErrorDomain else { return ns.localizedDescription }
        switch ns.code {
        case NSURLErrorNotConnectedToInternet: return "This iPhone has no internet."
        case NSURLErrorTimedOut: return "It didn't answer in time."
        case NSURLErrorCannotFindHost, NSURLErrorDNSLookupFailed: return "The name wasn't found. Tailscale may be off."
        case NSURLErrorCannotConnectToHost: return "It refused the connection. The server may not be running."
        case NSURLErrorNetworkConnectionLost: return "The connection dropped."
        case NSURLErrorSecureConnectionFailed, NSURLErrorServerCertificateUntrusted,
             NSURLErrorServerCertificateHasBadDate, NSURLErrorServerCertificateNotYetValid:
            return "The secure connection failed."
        default: return ns.localizedDescription
        }
    }
}

/// Job pictures, kept on disk so the history still shows them offline.
actor ImageStore {
    static let shared = ImageStore()

    private let memory = NSCache<NSString, UIImage>()
    private let folder: URL
    private var inFlight: [URL: Task<UIImage?, Never>] = [:]

    init() {
        let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        folder = base.appendingPathComponent("job-images", isDirectory: true)
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        memory.countLimit = 120
    }

    func image(_ url: URL, token: String) async -> UIImage? {
        let key = cacheKey(url)
        if let m = memory.object(forKey: key as NSString) { return m }
        let file = folder.appendingPathComponent(key)
        if let d = try? Data(contentsOf: file), let img = UIImage(data: d) {
            memory.setObject(img, forKey: key as NSString)
            return img
        }
        if let running = inFlight[url] { return await running.value }
        let t = Task<UIImage?, Never> {
            guard let d = try? await ServerAPI.data(url, token: token), let img = UIImage(data: d) else { return nil }
            try? d.write(to: file, options: .atomic)
            return img
        }
        inFlight[url] = t
        let img = await t.value
        inFlight[url] = nil
        if let img { memory.setObject(img, forKey: key as NSString) }
        return img
    }

    /// Saves a picture the phone took itself, under a made-up path.
    func store(_ data: Data, path: String) {
        let file = folder.appendingPathComponent(cacheKey(path))
        try? data.write(to: file, options: .atomic)
    }

    func local(path: String) -> UIImage? {
        let key = cacheKey(path)
        if let m = memory.object(forKey: key as NSString) { return m }
        guard let d = try? Data(contentsOf: folder.appendingPathComponent(key)), let img = UIImage(data: d) else { return nil }
        memory.setObject(img, forKey: key as NSString)
        return img
    }

    private func cacheKey(_ url: URL) -> String { cacheKey(url.path) }

    private func cacheKey(_ path: String) -> String {
        let safe = path.map { $0.isLetter || $0.isNumber || $0 == "." || $0 == "-" ? $0 : "_" }
        return String(safe.suffix(150))
    }
}

import Foundation

/// Reads when a sideloaded copy stops opening. The provisioning profile that
/// iloader embeds (embedded.mobileprovision) is a signed blob with a plain
/// XML property list inside; its ExpirationDate is the deadline.
public enum Signing {
    public static func expiry(profile data: Data) -> Date? {
        guard let start = data.range(of: Data("<?xml".utf8)),
              let end = data.range(of: Data("</plist>".utf8), in: start.lowerBound..<data.endIndex) else { return nil }
        let xml = data.subdata(in: start.lowerBound..<end.upperBound)
        guard let plist = try? PropertyListSerialization.propertyList(from: xml, options: [], format: nil),
              let dict = plist as? [String: Any] else { return nil }
        return dict["ExpirationDate"] as? Date
    }

    /// When to remind: a day before it runs out, or nil when that time has passed.
    public static func reminderDate(expires: Date, now: Date) -> Date? {
        let at = expires.addingTimeInterval(-86_400)
        return at > now ? at : nil
    }
}

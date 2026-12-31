import Foundation

/// A place in the app. Everything the app can't show itself opens in Gluons Web.
public enum Destination: Hashable, Sendable {
    case live, feed, you, connections
    case approvals(id: String?)
    case problems(id: String?)
    case automations
    case automation(id: String)
    case run(id: String)
    case store(plan: String)
    case web(path: String)

    /// Reads a path the server gave with an alert. Text from outside can choose a page, never an address or an action.
    public init?(path: String) {
        guard path.hasPrefix("/"), !path.hasPrefix("//"), path.count <= 500, !path.contains("\\"),
              path.unicodeScalars.allSatisfy({ $0.value > 0x20 && $0.value != 0x7F }) else { return nil }
        let bare = String(path.prefix { $0 != "?" && $0 != "#" })
        let parts = bare.split(separator: "/").map(String.init)
        guard !parts.contains(where: { $0 == ".." || $0 == "." || $0.contains("%") }) else { return nil }
        let isID = { (text: String) in !text.isEmpty && text.count <= 80 && text.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "_" || $0 == "-") } }
        switch (parts.first, parts.count) {
        case (nil, _): self = .feed
        case ("live", 1): self = .live
        case ("profile", 1): self = .you
        case ("connections", 1): self = .connections
        case ("approvals", 1): self = .approvals(id: nil)
        case ("approvals", 2) where isID(parts[1]): self = .approvals(id: parts[1])
        case ("store", 2) where isID(parts[1]): self = .store(plan: parts[1])
        case ("incidents", 1): self = .problems(id: nil)
        case ("incidents", 2) where isID(parts[1]): self = .problems(id: parts[1])
        case ("automations", 1): self = .automations
        case ("automations", 2) where isID(parts[1]), ("tasks", 2) where isID(parts[1]): self = .automation(id: parts[1])
        case ("runs", 2) where isID(parts[1]): self = .run(id: parts[1])
        case ("tasks", 4) where parts[2] == "runs" && isID(parts[3]), ("automations", 4) where parts[2] == "runs" && isID(parts[3]): self = .run(id: parts[3])
        default: self = .web(path: path)
        }
    }

    /// A link someone opened. Only this build's own website counts.
    public init?(url: URL, configuration: ServerConfiguration) {
        let own = configuration.webURL
        guard url.scheme == own.scheme, url.host() == own.host(), url.port == own.port, url.user() == nil, url.password() == nil else { return nil }
        self.init(path: url.path(percentEncoded: true).isEmpty ? "/" : url.path(percentEncoded: true))
    }
}

/// What an alert from Apple's push service carries. It names a business and a page; the app reads the rest from the server.
public struct PushMessage: Equatable, Sendable {
    public let organizationId: String
    public let notificationId: String?
    public let destination: Destination

    public init?(userInfo: [AnyHashable: Any]) {
        guard let details = userInfo["gluons"] as? [String: Any], let organization = details["organization_id"] as? String, !organization.isEmpty else { return nil }
        organizationId = organization
        notificationId = details["notification_id"] as? String
        destination = (details["link"] as? String).flatMap(Destination.init(path:)) ?? .feed
    }
}

import Foundation

/// Which Gluons this build talks to. It is fixed when the app is built and never comes from a link or a server reply.
public struct ServerConfiguration: Sendable, Hashable {
    public let apiURL: URL
    public let webURL: URL

    public enum Problem: Error, Equatable, LocalizedError {
        case missing(String)
        case notSecure(String)

        public var errorDescription: String? {
            switch self {
            case .missing(let name): "This build of Gluons has no \(name). Set it in Config/Local.xcconfig and build again."
            case .notSecure(let address): "Gluons only connects over https. This build points to \(address)."
            }
        }
    }

    public init(api: String?, web: String?, allowsLocalServer: Bool) throws {
        apiURL = try Self.checked(api, name: "API address", allowsLocalServer: allowsLocalServer)
        webURL = try Self.checked(web, name: "web address", allowsLocalServer: allowsLocalServer)
    }

    /// Passkeys belong to this host. The server refuses any other.
    public var passkeyHost: String { webURL.host() ?? "" }

    private static func checked(_ text: String?, name: String, allowsLocalServer: Bool) throws -> URL {
        let trimmed = (text ?? "").trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty, let url = URL(string: trimmed), let host = url.host(), !host.isEmpty, url.user() == nil,
              url.query() == nil, url.fragment() == nil else { throw Problem.missing(name) }
        let isLocal = ["localhost", "127.0.0.1", "::1"].contains(host)
        guard url.scheme == "https" || (allowsLocalServer && url.scheme == "http" && isLocal) else { throw Problem.notSecure(trimmed) }
        return url
    }

    /// A page of Gluons Web, for the work that stays in the browser.
    public func webPage(_ path: String) -> URL {
        let safe = path.hasPrefix("/") && !path.hasPrefix("//") ? path : "/"
        return URL(string: safe, relativeTo: webURL)?.absoluteURL ?? webURL
    }
}

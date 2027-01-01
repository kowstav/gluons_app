import Foundation

/// What went wrong, in the server's own words where it gave some.
public struct APIError: Error, LocalizedError, Hashable, Sendable {
    public let code: String
    public let message: String
    public let status: Int
    public let retryAfter: Int?

    public init(code: String, message: String, status: Int, retryAfter: Int? = nil) {
        self.code = code
        self.message = message
        self.status = status
        self.retryAfter = retryAfter
    }

    public var errorDescription: String? {
        guard let retryAfter, retryAfter > 0 else { return message }
        let wait = retryAfter < 90 ? "\(retryAfter) seconds" : "\(Int((Double(retryAfter) / 60).rounded(.up))) minutes"
        return "\(message) You can try again in \(wait)."
    }

    /// The device could not reach Gluons at all, so nothing changed on the server that we know of.
    public var isOffline: Bool { code == "OFFLINE" || code == "UNREACHABLE" }
    public var isSignedOut: Bool { status == 401 && code != "MFA_REQUIRED" }

    static let signedOut = APIError(code: "AUTH_REQUIRED", message: "Sign in to continue.", status: 401)
    static let unreadable = APIError(code: "UNREADABLE_REPLY", message: "Gluons sent a reply this version of the app can't read. Check for an update.", status: 0)

    static func transport(_ error: URLError) -> APIError {
        switch error.code {
        case .notConnectedToInternet, .dataNotAllowed, .internationalRoamingOff:
            APIError(code: "OFFLINE", message: "You're offline. Connect to the internet and try again.", status: 0)
        case .timedOut:
            APIError(code: "UNREACHABLE", message: "Gluons took too long to answer. Check whether your change went through before you repeat it.", status: 0)
        case .secureConnectionFailed, .serverCertificateUntrusted, .serverCertificateHasBadDate, .serverCertificateNotYetValid,
             .serverCertificateHasUnknownRoot, .appTransportSecurityRequiresSecureConnection:
            APIError(code: "INSECURE", message: "This network didn't allow a secure connection to Gluons. Try another network.", status: 0)
        default:
            APIError(code: "UNREACHABLE", message: "Can't reach Gluons right now. Check your connection and try again.", status: 0)
        }
    }
}

struct ErrorReply: Decodable {
    struct Body: Decodable {
        struct Details: Decodable {
            struct Field: Decodable { let field: String; let message: String }
            let fields: [Field]?
            let retryAfterSeconds: Int?
        }
        let code: String?
        let message: String?
        let details: Details?
    }
    let error: Body?
}

import Foundation

/// Talks to the Gluons API with the same sign-in, CSRF and business checks as Gluons Web.
public actor APIClient {
    public enum Method: String, Sendable { case get = "GET", post = "POST", put = "PUT", patch = "PATCH", delete = "DELETE" }

    public nonisolated let configuration: ServerConfiguration
    private let store: any CredentialStore
    private let session: URLSession
    private let userAgent: String
    private var credentials: Credentials
    /// Goes up when someone signs out. With the proof below, it keeps a late reply to one sign-in from touching the next.
    private var generation = 0

    public init(configuration: ServerConfiguration, store: any CredentialStore, userAgent: String, protocolClasses: [AnyClass]? = nil) {
        self.configuration = configuration
        self.store = store
        self.userAgent = userAgent
        credentials = store.load() ?? Credentials()
        // Nothing about a business is written to disk: no cache, and cookies only through the Keychain store.
        let settings = URLSessionConfiguration.ephemeral
        settings.urlCache = nil
        settings.requestCachePolicy = .reloadIgnoringLocalCacheData
        settings.httpCookieStorage = nil
        settings.httpShouldSetCookies = false
        settings.httpCookieAcceptPolicy = .never
        settings.timeoutIntervalForRequest = 30
        settings.tlsMinimumSupportedProtocolVersion = .TLSv12
        if let protocolClasses { settings.protocolClasses = protocolClasses }
        session = URLSession(configuration: settings, delegate: RefuseRedirects(), delegateQueue: nil)
    }

    /// A sign-in that waits for its emailed code already has a cookie, and no proof yet.
    public var hasSession: Bool { credentials.csrfToken != nil }

    /// Only the answer to one of these ends the sign-in on this device.
    private static let whoIsSignedIn: Set = ["/v1/auth/session", "/v1/organizations/current"]

    /// `organization` names the business on screen. The server refuses the request if another one is active by now.
    public func send<Reply: Decodable & Sendable>(_ method: Method, _ path: String, query: [String: String?] = [:], body: JSONValue? = nil,
                                                  organization: String? = nil, as type: Reply.Type = Reply.self) async throws -> Reply {
        let data = try await data(method, path, query: query, body: body, organization: organization)
        do { return try Coding.decoder().decode(Reply.self, from: data) } catch { throw APIError.unreadable }
    }

    public func send(_ method: Method, _ path: String, body: JSONValue? = nil, organization: String? = nil) async throws {
        _ = try await data(method, path, body: body, organization: organization)
    }

    public func data(_ method: Method, _ path: String, query: [String: String?] = [:], body: JSONValue? = nil,
                     organization: String? = nil) async throws -> Data {
        let asksWhoIsSignedIn = Self.whoIsSignedIn.contains(path)
        // Someone may have signed out just before this. The server would refuse, and by then the next person may be signing in.
        if asksWhoIsSignedIn, !hasSession { throw APIError.signedOut }
        let request = try request(method, path, query: query, body: body, organization: organization)
        // The server makes the proof from the sign-in, so each sign-in has its own.
        let started = generation, proof = credentials.csrfToken
        let data: Data, response: URLResponse
        do { (data, response) = try await session.data(for: request) }
        catch let error as URLError where error.code == .cancelled { throw CancellationError() }
        catch let error as URLError { throw APIError.transport(error) }
        guard let reply = response as? HTTPURLResponse else { throw APIError.unreadable }
        guard started == generation, proof == nil || proof == credentials.csrfToken else { throw CancellationError() }
        remember(reply, body: data)
        guard (200..<300).contains(reply.statusCode) else {
            let error = Self.error(from: data, reply: reply)
            if asksWhoIsSignedIn, error.isSignedOut { forget() }
            throw error
        }
        return data
    }

    /// Drops the sign-in from this device. Signing out on the server is a separate request.
    public func forget() {
        generation += 1
        credentials = Credentials()
        try? store.save(nil)
    }

    func request(_ method: Method, _ path: String, query: [String: String?], body: JSONValue?, organization: String?) throws -> URLRequest {
        guard path.hasPrefix("/v1/"), !path.contains(".."), !path.contains("?"), !path.contains("#"),
              var parts = URLComponents(url: configuration.apiURL, resolvingAgainstBaseURL: false) else { throw APIError.unreadable }
        parts.percentEncodedPath = parts.percentEncodedPath.trimmingSuffix("/") + path
        let items = query.compactMap { name, value in value.map { URLQueryItem(name: name, value: $0) } }.sorted { $0.name < $1.name }
        // "+" is a space to the server, so a cursor that contains one has to be escaped by hand.
        if !items.isEmpty { parts.queryItems = items; parts.percentEncodedQuery = parts.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B") }
        guard let url = parts.url else { throw APIError.unreadable }
        var request = URLRequest(url: url)
        request.httpMethod = method.rawValue
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.setValue(userAgent, forHTTPHeaderField: "User-Agent")
        if let organization { request.setValue(organization, forHTTPHeaderField: "X-Expected-Organization") }
        if let body {
            request.httpBody = try JSONEncoder().encode(body)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        if method != .get, let token = credentials.csrfToken { request.setValue(token, forHTTPHeaderField: "X-CSRF-Token") }
        let now = Date()
        let cookies = credentials.cookies.filter { $0.value.expires.map { $0 > now } ?? true }
        if !cookies.isEmpty {
            request.setValue(cookies.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value.value)" }.joined(separator: "; "), forHTTPHeaderField: "Cookie")
        }
        return request
    }

    private func remember(_ reply: HTTPURLResponse, body: Data) {
        var next = credentials
        if let url = reply.url, let headers = reply.allHeaderFields as? [String: String] {
            for cookie in HTTPCookie.cookies(withResponseHeaderFields: headers, for: url) {
                if cookie.value.isEmpty || cookie.expiresDate.map({ $0 <= Date() }) == true { next.cookies[cookie.name] = nil }
                else { next.cookies[cookie.name] = .init(value: cookie.value, expires: cookie.expiresDate) }
            }
        }
        struct Token: Decodable { let csrfToken: String? }
        if (200..<300).contains(reply.statusCode), let token = (try? Coding.decoder().decode(Token.self, from: body))?.csrfToken { next.csrfToken = token }
        guard next != credentials else { return }
        credentials = next
        // The sign-in still works until the app closes. The next launch asks for it again.
        try? store.save(next)
    }

    private static func error(from data: Data, reply: HTTPURLResponse) -> APIError {
        let body = (try? Coding.decoder().decode(ErrorReply.self, from: data))?.error
        let fields = body?.details?.fields?.map { "\(Words.sentence(Words.human($0.field))): \($0.message)" }.joined(separator: "\n")
        let message = fields.flatMap { $0.isEmpty ? nil : $0 } ?? body?.message
            ?? (reply.statusCode >= 500 ? "Gluons has a problem on its side. Try again shortly." : "Gluons couldn't do that (\(reply.statusCode)).")
        return APIError(code: body?.code ?? "REQUEST_FAILED", message: message, status: reply.statusCode, retryAfter: body?.details?.retryAfterSeconds)
    }
}

/// The API never redirects. Following one could carry the sign-in to another address.
private final class RefuseRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

extension String {
    func trimmingSuffix(_ suffix: String) -> String { hasSuffix(suffix) ? String(dropLast(suffix.count)) : self }
}

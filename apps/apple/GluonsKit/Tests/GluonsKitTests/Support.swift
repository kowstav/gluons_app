import Foundation
@testable import GluonsKit

/// Answers requests inside the test process. Each client gets its own script, so tests can run side by side.
final class StubServer: URLProtocol, @unchecked Sendable {
    struct Reply: Sendable {
        var status = 200
        var headers: [String: String] = [:]
        var body = "{}"
        var error: URLError.Code?
        var delay: TimeInterval = 0
    }
    typealias Script = @Sendable (URLRequest, Data) -> Reply

    private static let lock = NSLock()
    nonisolated(unsafe) private static var scripts: [String: Script] = [:]

    static func client(host: String = "\(UUID().uuidString.lowercased()).example", store: any CredentialStore = MemoryCredentialStore(), script: @escaping Script) throws -> APIClient {
        lock.withLock { scripts[host] = script }
        let configuration = try ServerConfiguration(api: "https://\(host)/api", web: "https://\(host)", allowsLocalServer: false)
        return APIClient(configuration: configuration, store: store, userAgent: "Gluons/1.0 (test)", protocolClasses: [StubServer.self])
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        guard let url = request.url, let script = Self.lock.withLock({ Self.scripts[url.host() ?? ""] }) else {
            client?.urlProtocol(self, didFailWithError: URLError(.cannotFindHost))
            return
        }
        let reply = script(request, Self.body(of: request))
        // One thread serves every request, so waiting on it would hold up the replies that are meant to overtake this one.
        if reply.delay > 0 { DispatchQueue.global().asyncAfter(deadline: .now() + reply.delay) { self.deliver(reply, from: url) } } else { deliver(reply, from: url) }
    }

    private func deliver(_ reply: Reply, from url: URL) {
        if let code = reply.error { client?.urlProtocol(self, didFailWithError: URLError(code)); return }
        let response = HTTPURLResponse(url: url, statusCode: reply.status, httpVersion: "HTTP/1.1", headerFields: reply.headers)!
        if (300..<400).contains(reply.status), let target = reply.headers["Location"].flatMap(URL.init(string:)) {
            client?.urlProtocol(self, wasRedirectedTo: URLRequest(url: target), redirectResponse: response)
        }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(reply.body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    private static func body(of request: URLRequest) -> Data {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var data = Data(), buffer = [UInt8](repeating: 0, count: 4096)
        while case let count = stream.read(&buffer, maxLength: buffer.count), count > 0 { data.append(buffer, count: count) }
        return data
    }
}

/// Remembers what was asked.
final class Log: @unchecked Sendable {
    private let lock = NSLock()
    private var items: [URLRequest] = []
    func add(_ request: URLRequest) { lock.withLock { items.append(request) } }
    var requests: [URLRequest] { lock.withLock { items } }
    func count(_ path: String) -> Int { requests.count { $0.url?.path().hasSuffix(path) == true } }
}

func decode<Value: Decodable>(_ json: String) throws -> Value { try Coding.decoder().decode(Value.self, from: Data(json.utf8)) }

func notice(_ id: String, _ time: String, title: String = "Price went up", severity: String = "action", read: Bool = false, acknowledged: Bool = false, link: String? = nil) throws -> Notice {
    try decode(#"{"id":"\#(id)","kind":"cost_drift","severity":"\#(severity)","title":"\#(title)","body":"b","link":\#(link.map { #""\#($0)""# } ?? "null"),"read":\#(read),"recipient_role":null,"acknowledged":\#(acknowledged),"escalated":false,"email":null,"created_at":"\#(time)"}"#)
}

func receipt(status: String, verified: Bool = false) throws -> Receipt {
    try decode(#"{"id":"rct_1","action":"erp.order.create","mode":"live","environment":"simulator","provider":"erpnext","status":"\#(status)","verified":\#(verified),"verified_at":\#(verified ? #""2026-03-04T10:00:00+00:00""# : "null"),"provider_object_id":null,"readback":{"currency":"EUR"},"warnings":[],"irreversible":false,"amount_minor":17800,"approval_id":null,"attempts":1,"created_at":"2026-03-04T10:00:00.123456+00:00"}"#)
}

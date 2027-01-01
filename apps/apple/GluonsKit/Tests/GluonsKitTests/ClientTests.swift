import Foundation
import Testing
@testable import GluonsKit

private let signedInCookies = "gluons_session=secret; Path=/; HttpOnly; Secure, gluons_csrf=c; Path=/; Secure"
private let current = #"{"id":"org_1","name":"Acme","role":"owner","country":"US","timezone":"America/New_York","permissions":["approvals:decide"],"emergency_stop_at":null}"#
private func session(active: String? = "org_1", pending: Bool = false, second: Bool = true, required: Bool = false) -> String {
    #"{"user":{"id":"usr_1","email":"a@b.example","display_name":"A"},"active_organization_id":\#(active.map { "\"\($0)\"" } ?? "null"),"organizations":[{"id":"org_1","name":"Acme","industry":null,"country":"US","role":"owner"},{"id":"org_2","name":"Two","industry":null,"country":null,"role":"viewer"}],"mfa_pending":\#(pending),"second_factor":\#(second),"owner_second_factor_required":\#(required),"csrf_token":"csrf-2","environment":"test"}"#
}
private func failure(_ code: String, _ message: String = "No.", details: String = "null") -> String { #"{"error":{"code":"\#(code)","message":"\#(message)","details":\#(details)}}"# }

@Suite struct ClientTests {
    @Test func theSignInIsKeptAndSentBackWithItsProof() async throws {
        let log = Log(), store = MemoryCredentialStore()
        let client = try StubServer.client(store: store) { request, _ in
            log.add(request)
            return request.url!.path().hasSuffix("/login") ? .init(headers: ["Set-Cookie": signedInCookies], body: #"{"status":"signed_in","csrf_token":"csrf-1"}"#) : .init()
        }
        try await AccountAPI(client: client).signIn(email: "a@b.example", password: "p")
        try await BusinessAPI(client: client, id: "org_1").markRead("ntf_1")
        _ = try await client.data(.get, "/v1/x")
        let sent = log.requests
        #expect(sent[0].value(forHTTPHeaderField: "Cookie") == nil && sent[0].value(forHTTPHeaderField: "X-CSRF-Token") == nil)
        #expect(sent[1].value(forHTTPHeaderField: "Cookie") == "gluons_csrf=c; gluons_session=secret")
        #expect(sent[1].value(forHTTPHeaderField: "X-CSRF-Token") == "csrf-1")
        #expect(sent[1].value(forHTTPHeaderField: "X-Expected-Organization") == "org_1")
        #expect(sent[1].url?.path() == "/api/v1/notifications/ntf_1/read")
        #expect(sent[2].value(forHTTPHeaderField: "X-CSRF-Token") == nil, "reads need no proof")
        #expect(store.load()?.csrfToken == "csrf-1" && store.load()?.cookies["gluons_session"]?.value == "secret")
    }

    @Test func aRedirectNeverCarriesTheSignInAway() async throws {
        let log = Log(), store = MemoryCredentialStore(Credentials(cookies: ["gluons_session": .init(value: "secret")]))
        let thief = try StubServer.client(host: "thief-\(UUID().uuidString.lowercased()).example") { request, _ in log.add(request); return .init() }
        let target = thief.configuration.apiURL.absoluteString + "/v1/x"
        let client = try StubServer.client(store: store) { _, _ in .init(status: 302, headers: ["Location": target]) }
        await #expect(throws: APIError.self) { _ = try await client.data(.get, "/v1/x") }
        #expect(log.requests.isEmpty)
    }

    @Test func oddPathsAreRefusedAndCursorsAreEscaped() async throws {
        let log = Log()
        let client = try StubServer.client { request, _ in log.add(request); return .init(body: #"{"notifications":[],"next_cursor":null}"#) }
        for path in ["/admin", "/v1/../x", "/v1/x?y=1", "/v1/x#y", "https://evil.example/v1/x"] { await #expect(throws: APIError.self) { _ = try await client.data(.get, path) } }
        _ = try await BusinessAPI(client: client, id: "org_1").feed(before: "a+b&c=d e")
        #expect(log.requests.map { $0.url!.query(percentEncoded: true) } == ["before=a%2Bb%26c%3Dd%20e"])
    }

    @Test func expiredAndClearedCookiesAreDropped() async throws {
        let store = MemoryCredentialStore(Credentials(cookies: ["old": .init(value: "x", expires: .distantPast), "gluons_session": .init(value: "s", expires: .distantFuture)], csrfToken: "c"))
        let log = Log()
        let client = try StubServer.client(store: store) { request, _ in
            log.add(request)
            return .init(headers: ["Set-Cookie": "gluons_session=\"\"; Max-Age=0; Path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT"])
        }
        _ = try await client.data(.get, "/v1/x")
        #expect(log.requests[0].value(forHTTPHeaderField: "Cookie") == "gluons_session=s")
        #expect(store.load()?.cookies["gluons_session"] == nil)
    }

    @Test func aLateReplyCannotBringASignInBack() async throws {
        let store = MemoryCredentialStore(Credentials(cookies: ["gluons_session": .init(value: "first")], csrfToken: "c"))
        let client = try StubServer.client(store: store) { _, _ in .init(headers: ["Set-Cookie": signedInCookies], body: #"{"csrf_token":"late"}"#, delay: 0.3) }
        let slow = Task { try await client.data(.get, "/v1/x") }
        try await Task.sleep(for: .milliseconds(80))
        await client.forget()
        await #expect(throws: CancellationError.self) { _ = try await slow.value }
        #expect(store.load() == nil)
        #expect(await client.hasSession == false)
    }

    @Test func failuresReadLikeSentences() async throws {
        let cases: [(StubServer.Reply, String, String)] = [
            (.init(status: 429, body: failure("RATE_LIMITED", "Too many attempts.", details: #"{"retry_after_seconds":120}"#)), "RATE_LIMITED", "Too many attempts. You can try again in 2 minutes."),
            (.init(status: 422, body: failure("VALIDATION_FAILED", "Bad.", details: #"{"fields":[{"field":"delivery_date","message":"Use a real date."}]}"#)), "VALIDATION_FAILED", "Delivery date: Use a real date."),
            (.init(status: 502, body: "<html>bad gateway</html>"), "REQUEST_FAILED", "Gluons has a problem on its side. Try again shortly."),
            (.init(error: .notConnectedToInternet), "OFFLINE", "You're offline. Connect to the internet and try again."),
            (.init(error: .timedOut), "UNREACHABLE", "Gluons took too long to answer. Check whether your change went through before you repeat it."),
            (.init(error: .serverCertificateUntrusted), "INSECURE", "This network didn't allow a secure connection to Gluons. Try another network."),
        ]
        for (reply, code, message) in cases {
            let client = try StubServer.client { _, _ in reply }
            let error = await #expect(throws: APIError.self) { _ = try await client.data(.get, "/v1/x") }
            #expect(error?.code == code && error?.localizedDescription == message)
        }
        let odd = try StubServer.client { _, _ in .init(body: #"{"notifications":"no"}"#) }
        await #expect(throws: APIError.unreadable) { _ = try await BusinessAPI(client: odd, id: "o").feed() }
    }

    @Test func aDecisionNamesTheVersionOnScreen() async throws {
        let bodies = Log()
        let approval: Approval = try decode(#"{"id":"apr_1","kind":"approval","action":"erp.order.create","risk_tier":"R2","title":"t","summary":"s","external_system":"ERPNext","environment":"simulator","records_before":{},"records_after_preview":{"currency":"USD"},"source_evidence":[],"estimated_cost_usd":null,"amount_minor":100,"required_approvals":1,"status":"pending","expires_at":"2026-03-04T10:00:00Z","created_at":"2026-03-04T10:00:00Z","decided_at":null,"version":7}"#)
        let client = try StubServer.client { request, body in
            var copy = request; copy.httpBody = body; bodies.add(copy)
            return .init(status: 409, body: failure("CONFLICT", "This request changed."))
        }
        await #expect(throws: APIError.self) { try await BusinessAPI(client: client, id: "org_1").decide(approval, approve: true, reason: "") }
        let sent = try JSONDecoder().decode(JSONValue.self, from: try #require(bodies.requests.first?.httpBody))
        #expect(sent == ["decision": "approve", "expected_version": 7])
    }

    private static let newSignIn = StubServer.Reply(headers: ["Set-Cookie": "gluons_session=new; Path=/; Secure; HttpOnly"], body: #"{"csrf_token":"n"}"#)

    @Test func askingWhoIsSignedInWithNobodySignedInLeavesASignInAlone() async throws {
        let client = try StubServer.client { request, _ in
            if request.url!.path().hasSuffix("/session") { return .init(status: 401, body: failure("AUTH_REQUIRED"), delay: 0.05) }
            var reply = Self.newSignIn
            reply.delay = 0.1
            return reply
        }
        let asked = Task { try await client.send(.get, "/v1/auth/session") }
        try await Task.sleep(for: .milliseconds(20))
        try await client.send(.post, "/v1/demo/sign-in")
        await #expect(throws: APIError.self) { try await asked.value }
        #expect(await client.hasSession)
    }

    @Test(arguments: [[:], ["Set-Cookie": "gluons_session=\"\"; Max-Age=0; Path=/"]])
    func aRefusalOfTheOldSignInLeavesTheNewOneAlone(headers: [String: String]) async throws {
        let store = MemoryCredentialStore(Credentials(cookies: ["gluons_session": .init(value: "old")], csrfToken: "c"))
        let client = try StubServer.client(store: store) { request, _ in
            if request.url!.path().hasSuffix("/login") { return Self.newSignIn }
            let isNew = request.value(forHTTPHeaderField: "Cookie")?.contains("=new") == true
            return .init(status: 401, headers: headers, body: failure("AUTH_REQUIRED"), delay: isNew ? 0 : 0.3)
        }
        let asked = Task { try await client.send(.get, "/v1/auth/session") }
        try await Task.sleep(for: .milliseconds(50))
        try await client.send(.post, "/v1/auth/login")
        await #expect(throws: CancellationError.self) { try await asked.value }
        #expect(await client.hasSession, "the new sign-in stays")
        #expect(store.load()?.cookies["gluons_session"]?.value == "new" && store.load()?.csrfToken == "n")
        await #expect(throws: APIError.self) { try await client.send(.get, "/v1/auth/session") }
        #expect(await client.hasSession == false, "and its own refusal still ends it")
        #expect(store.load() == nil)
    }

    @Test func theKeychainKeepsServersApart() throws {
        guard ProcessInfo.processInfo.environment["GLUONS_TEST_KEYCHAIN"] == "1" else { return }
        let service = "ai.gluons.tests.\(UUID().uuidString)"
        let one = KeychainCredentialStore(service: service, server: URL(string: "https://one.example")!), two = KeychainCredentialStore(service: service, server: URL(string: "https://two.example")!)
        defer { try? one.save(nil); try? two.save(nil) }
        let first = Credentials(cookies: ["gluons_session": .init(value: "a", expires: Date(timeIntervalSince1970: 2_000_000_000))], csrfToken: "x")
        #expect(one.load() == nil)
        try one.save(first)
        #expect(one.load() == first && two.load() == nil)
        try one.save(Credentials(cookies: [:], csrfToken: "y"))
        #expect(one.load()?.csrfToken == "y")
        try one.save(nil)
        #expect(one.load() == nil)
    }
}

@MainActor @Suite struct AppModelTests {
    private func model(signedIn: Bool = true, _ script: @escaping StubServer.Script) throws -> AppModel {
        AppModel(client: try StubServer.client(store: MemoryCredentialStore(signedIn ? Credentials(cookies: ["gluons_session": .init(value: "s")], csrfToken: "c") : nil), script: script))
    }

    @Test func eachKindOfSignInOpensTheRightScreen() async throws {
        let cases: [(String, (AppModel.Phase) -> Bool)] = [
            (session(), { if case .ready(let business) = $0 { business.id == "org_1" && business.can(.decideApprovals) && !business.can(.emergencyStop) } else { false } }),
            (session(pending: true), { $0 == .needsCode }), (session(active: nil), { $0 == .chooseBusiness }), (session(active: "org_gone"), { $0 == .chooseBusiness }),
            (session(second: false, required: true), { $0 == .needsSecondFactor(business: "Acme") }),
        ]
        for (reply, expected) in cases {
            let model = try model { request, _ in request.url!.path().hasSuffix("/current") ? .init(body: current) : .init(body: reply) }
            await model.refresh()
            #expect(expected(model.phase), "\(model.phase)")
        }
        let nobody = try model(signedIn: false) { _, _ in Issue.record("Nobody is signed in, so nothing should be asked"); return .init() }
        await nobody.refresh()
        #expect(nobody.phase == .signedOut && nobody.signedOutNotice == nil)
    }

    @Test func aBadConnectionNeverSignsAnyoneOut() async throws {
        let offline = Flag()
        let model = try model { request, _ in
            if offline.isOn { return .init(error: .notConnectedToInternet) }
            return .init(body: request.url!.path().hasSuffix("/current") ? current : session())
        }
        offline.isOn = true
        await model.refresh()
        #expect(model.phase == .unreachable("You're offline. Connect to the internet and try again."))
        #expect(await model.client.hasSession)
        offline.isOn = false
        await model.refresh()
        #expect(model.organization?.id == "org_1")
        offline.isOn = true
        await model.refresh()
        #expect(model.organization?.id == "org_1", "what is on screen stays")
    }

    @Test func anEndedSignInIsNoticedFromAnyScreen() async throws {
        let ended = Flag()
        let model = try model { request, _ in
            ended.isOn ? .init(status: 401, body: failure("AUTH_REQUIRED")) : .init(body: request.url!.path().hasSuffix("/current") ? current : session())
        }
        await model.refresh()
        await model.noticed(APIError(code: "NOT_FOUND", message: "", status: 404))
        #expect(model.organization != nil)
        ended.isOn = true
        await model.noticed(APIError(code: "AUTH_REQUIRED", message: "", status: 401))
        #expect(model.phase == .signedOut && model.session == nil && model.signedOutNotice != nil)
        #expect(await model.client.hasSession == false)
    }

    /// Siri or a link can ask who is signed in while someone is away reading the email.
    @Test func aCheckWhileTheCodeIsOnItsWayLeavesThatSignInAlone() async throws {
        let log = Log()
        let model = try model(signedIn: false) { request, _ in
            log.add(request)
            let path = request.url!.path()
            if path.hasSuffix("/email-code/request") { return .init(headers: ["Set-Cookie": "gluons_email_sign_in=b; Path=/; Secure; HttpOnly"], body: #"{"challenge_id":"ch_1"}"#) }
            if path.hasSuffix("/email-code/verify") {
                guard request.value(forHTTPHeaderField: "Cookie")?.contains("gluons_email_sign_in=b") == true else { return .init(status: 401, body: failure("EMAIL_CODE_INVALID")) }
                return .init(headers: ["Set-Cookie": "gluons_session=new; Path=/; Secure; HttpOnly"], body: #"{"csrf_token":"n"}"#)
            }
            guard request.value(forHTTPHeaderField: "Cookie")?.contains("gluons_session=new") == true else { return .init(status: 401, body: failure("AUTH_REQUIRED")) }
            return .init(body: path.hasSuffix("/current") ? current : session())
        }
        let challenge = try await model.account.requestEmailCode("a@b.example")
        await model.refresh()
        #expect(model.phase == .signedOut && log.count("/session") == 0)
        try await model.signIn { try await model.account.signIn(email: "a@b.example", code: "123456", challenge: challenge) }
        #expect(model.organization?.id == "org_1")
    }

    /// On GitHub's Mac, signing in right after signing out was dropped once: a check that had begun before came back and cleared the new sign-in.
    @Test func aLateCheckNeverClearsTheNextSignIn() async throws {
        var dropped = 0, lost = 0
        for round in 0..<300 {
            let isOut = Flag()
            let model = try model { request, _ in
                let path = request.url!.path(), isNew = request.value(forHTTPHeaderField: "Cookie")?.contains("gluons_session=new") == true
                if path.hasSuffix("/logout") { isOut.isOn = true; return .init() }
                if path.hasSuffix("/sign-in") { return .init(headers: ["Set-Cookie": "gluons_session=new; Path=/; Secure; HttpOnly"], body: #"{"csrf_token":"n"}"#, delay: 0.002) }
                if isOut.isOn, !isNew { return .init(status: 401, body: failure("AUTH_REQUIRED"), delay: 0.001) }
                return .init(body: path.hasSuffix("/current") ? current : session())
            }
            await model.refresh()
            let late = (0..<4).map { number in
                Task {
                    for _ in 0..<(round % 40 + number * 3) { await Task.yield() }
                    await model.noticed(APIError(code: "AUTH_REQUIRED", message: "", status: 401))
                }
            }
            await model.signOut()
            do { try await model.signIn { try await model.account.demoSignIn() } } catch is CancellationError { dropped += 1 }
            for task in late { await task.value }
            if await !model.client.hasSession { lost += 1 }
        }
        #expect(dropped == 0 && lost == 0, "of 300 sign-ins, \(dropped) were dropped and \(lost) did not last")
    }

    @Test func signingOutOfflineClearsTheDeviceAndSaysWhatIsLeft() async throws {
        let model = try model { _, _ in .init(error: .notConnectedToInternet) }
        var stoppedAlerts = false
        model.beforeSignOut = { stoppedAlerts = true }
        await model.signOut()
        #expect(stoppedAlerts && model.phase == .signedOut && model.signedOutNotice?.contains("end this sign-in") == true)
        #expect(await model.client.hasSession == false)
    }

    @Test func anAlertForAnotherBusinessSwitchesOnlyToOneOfTheirs() async throws {
        let log = Log(), active = Flag()
        let model = try model { request, _ in
            log.add(request)
            let path = request.url!.path()
            if path.hasSuffix("/org_2/select") { active.isOn = true; return .init() }
            if path.hasSuffix("/current") { return .init(body: active.isOn ? current.replacingOccurrences(of: "org_1", with: "org_2") : current) }
            return .init(body: session(active: active.isOn ? "org_2" : "org_1"))
        }
        await model.refresh()
        await model.open(try #require(PushMessage(userInfo: ["gluons": ["organization_id": "org_stranger", "link": "/approvals/apr_1"]])))
        #expect(model.destination == nil && log.count("/select") == 0)
        await model.open(try #require(PushMessage(userInfo: ["gluons": ["organization_id": "org_2", "link": "/approvals/apr_1"]])))
        #expect(model.organization?.id == "org_2")
        #expect(model.takeDestination() == .approvals(id: "apr_1"))
        #expect(model.takeDestination() == nil)
    }

    @Test func aLinkWaitsUntilSomeoneIsSignedIn() async throws {
        let model = try model(signedIn: false) { _, _ in .init() }
        await model.refresh()
        model.open(url: model.configuration.webPage("/approvals/apr_9"))
        #expect(model.takeDestination() == nil && model.destination == .approvals(id: "apr_9"))
        model.open(url: URL(string: "https://evil.example/live")!)
        #expect(model.destination == .approvals(id: "apr_9"))
    }
}

final class Flag: @unchecked Sendable {
    private let lock = NSLock()
    private var value = false
    var isOn: Bool { get { lock.withLock { value } } set { lock.withLock { value = newValue } } }
}
